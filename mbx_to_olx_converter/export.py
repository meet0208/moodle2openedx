"""Components that write the staged OLX export tree."""
from __future__ import annotations

# from dataclasses import dataclass

from collections import OrderedDict
from dataclasses import dataclass

import hashlib
import json
import logging
import mimetypes
import re
import shutil
import uuid
# import zipfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape
from xml.etree.ElementTree import Element, ElementTree, SubElement

from .metadata import CourseMetadata
from .sections import ChoiceQuestion, ModuleMedia, SectionDefinition, SectionModule

logger = logging.getLogger(__name__)


def _load_assets_json(policy_dir: Path) -> tuple[Path, dict]:
    policy_dir.mkdir(parents=True, exist_ok=True)
    path = policy_dir / "assets.json"
    if path.exists():
        try:
            return path, json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return path, {}


def _write_assets_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=4), encoding="utf-8")


def _compute_md5(path: Path) -> str:
    hasher = hashlib.md5()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


class ExportContext:
    def __init__(self, metadata: CourseMetadata, sections: List[SectionDefinition], source_dir: Path) -> None:
        self.metadata = metadata
        self.sections = sections
        self.source_dir = source_dir
        self.video_assets: List[ModuleMedia] = []


class ExportStep(ABC):
    @abstractmethod
    def execute(self, course_dir: Path, context: ExportContext) -> None:
        ...


class ExportPipeline:
    def __init__(self, steps: Iterable[ExportStep]) -> None:
        self.steps = list(steps)

    def run(self, course_dir: Path, context: ExportContext) -> None:
        for step in self.steps:
            step.execute(course_dir, context)


@dataclass
class RenderedModule:
    kind: str
    display_name: str
    html_body: Optional[str] = None
    media_asset: Optional[ModuleMedia] = None
    problem_body: Optional[str] = None


class CourseXmlWriter(ExportStep):
    def execute(self, course_dir: Path, context: ExportContext) -> None:
        course_dir.mkdir(parents=True, exist_ok=True)
        root = self._build_root(context.metadata, context.sections)
        tree = self._build_tree(root)
        tree.write(course_dir / "course.xml", encoding="utf-8", xml_declaration=False)
        run_dir = course_dir / "course"
        run_dir.mkdir(exist_ok=True)
        run_root = self._build_root(context.metadata, context.sections)
        run_tree = self._build_tree(run_root)
        run_tree.write(run_dir / f"{context.metadata.run}.xml", encoding="utf-8", xml_declaration=False)

    def _build_root(self, metadata: CourseMetadata, sections: List[SectionDefinition]) -> Element:
        attrs = {
            "org": metadata.org,
            "course": metadata.course,
            "url_name": metadata.url_name,
        }
        if metadata.run:
            attrs["run"] = metadata.run
        display_name = metadata.full_name or metadata.short_name
        if display_name:
            attrs["display_name"] = display_name
        if metadata.course_image_filename:
            attrs["course_image"] = metadata.course_image_filename
        if metadata.start_date:
            attrs["start"] = metadata.start_date
            attrs["start_date"] = metadata.start_date
        if metadata.end_date:
            attrs["end"] = metadata.end_date
            attrs["end_date"] = metadata.end_date
        root = Element("course", attrs)
        self._attach_chapters(root, sections)
        return root

    def _attach_chapters(self, root: Element, sections: List[SectionDefinition]) -> None:
        for section in sections:
            chapter_attrs = {
                "url_name": section.chapter_url,
                "display_name": section.display_name,
            }
            chapter_node = Element("chapter", chapter_attrs)
            for module in section.modules:
                chapter_node.append(Element("sequential", {"url_name": module.sequential_url}))
            root.append(chapter_node)

    def _build_tree(self, root: Element) -> ElementTree:
        return ElementTree(root)


class ModuleRenderer(ABC):
    supported_module_types: Tuple[str, ...] = ()

    def supports(self, module_type: str) -> bool:
        return module_type.lower() in self.supported_module_types

    @abstractmethod
    def render(self, module: SectionModule, context: ExportContext) -> RenderedModule:
        ...


class ChoiceModuleRenderer(ModuleRenderer):
    supported_module_types = ("choice",)

    def render(self, module: SectionModule, context: ExportContext) -> RenderedModule:
        activity = module.activity
        choice_data = activity.choice_question if activity else None
        if not choice_data or not choice_data.options:
            return TextModuleRenderer().render(module, context)
        display_name = choice_data.display_name or module.display_name or "Choice"
        return RenderedModule(
            kind="problem",
            display_name=display_name,
            problem_body=self._build_problem_xml(display_name, choice_data),
        )

    def _build_problem_xml(self, display_name: str, choice_data: ChoiceQuestion) -> str:
        question_html = choice_data.question_html or display_name
        question_div = f"<div>{question_html}</div>"
        is_multiselect = len(choice_data.correct_option_ids) > 1
        container_tag = "choiceresponse" if is_multiselect else "multiplechoiceresponse"
        group_tag = "checkboxgroup" if is_multiselect else "choicegroup"
        lines: List[str] = []
        lines.append(
            f'<problem display_name="{xml_escape(display_name)}" markdown_edited="false" rerandomize="never" '
            'show_reset_button="false" showanswer="finished" weight="1.0">'
        )
        lines.append(f"  <{container_tag}>")
        lines.append(f"    {question_div}")
        lines.append(f"    <{group_tag}>")
        for option in choice_data.options:
            correct_attr = "true" if option.option_id in choice_data.correct_option_ids else "false"
            lines.append(f'      <choice correct="{correct_attr}">')
            lines.append(f"        <div>{option.text}</div>")
            lines.append("      </choice>")
        lines.append(f"    </{group_tag}>")
        lines.append(f"  </{container_tag}>")
        lines.append("</problem>")
        return "\n".join(lines)


class TextModuleRenderer(ModuleRenderer):
    supported_module_types = ("page", "label", "resource", "story", "url", "folder", "file")

    def render(self, module: SectionModule, context: ExportContext) -> RenderedModule:
        activity_description = module.activity.description if module.activity else None
        description = activity_description or module.display_name or "Module content"
        content = (
            description if "<html" in description.lower() else f"<div>{description}</div>"
        )
        return RenderedModule(kind="html", display_name=module.display_name or "Text Module", html_body=content)


# class MultipleChoiceModuleRenderer(ModuleRenderer):
#     supported_module_types = ("quiz", "choice", "lesson")

#     def render(self, module: SectionModule, context: ExportContext) -> RenderedModule:
#         snippet = module.activity.description if module.activity else None
#         description = snippet or "Select the correct answer from the choices provided."
#         content = (
#             "<section>"
#             f"<h3>{module.display_name}</h3>"
#             f"<p>{description}</p>"
#             "<p><em>This Moodle quiz has been imported as a placeholder problem.</em></p>"
#             "</section>"
#         )
#         return RenderedModule(kind="html", display_name=module.display_name or "Quiz", html_body=content)


class MediaModuleRenderer(ModuleRenderer):
    supported_module_types = ("video",)

    def render(self, module: SectionModule, context: ExportContext) -> RenderedModule:
        if module.activity and module.activity.media_files:
            return RenderedModule(
                kind="video",
                display_name=module.display_name or "Media",
                media_asset=module.activity.media_files[0],
            )
        description = module.activity.description if module.activity else "Media content from Moodle."
        media_note = (
            "<p>SCORM module is available for download.</p>"
            if module.activity and module.activity.scorm_zip
            else "<p>Media asset available.</p>"
        )
        video_src = self._extract_media_src(description)
        video_block = (
            f'<video controls preload="metadata"><source src="{video_src}"></video>'
            if video_src
            else ""
        )
        content = (
            "<section>"
            f"<h3>{module.display_name}</h3>"
            f"<div>{description}</div>"
            f"{video_block}"
            f"{media_note}"
            "</section>"
        )
        return RenderedModule(kind="html", display_name=module.display_name or "Media", html_body=content)

    def _extract_media_src(self, html: str) -> Optional[str]:
        if not html:
            return None
        pattern = re.compile(r'src=[\'"]([^\'"]+)[\'"]', re.IGNORECASE)
        for match in pattern.findall(html):
            lower = match.lower()
            if lower.endswith((".mp4", ".webm", ".ogg")):
                return match
            if "youtube.com" in lower or "youtu.be" in lower:
                return match
        return None


class SectionStructureWriter(ExportStep):
    def __init__(self, renderers: Optional[List[ModuleRenderer]] = None) -> None:
        self._renderers = renderers or [
            ChoiceModuleRenderer(),
            # MultipleChoiceModuleRenderer(),
            MediaModuleRenderer(),
            TextModuleRenderer(),
        ]

    def execute(self, course_dir: Path, context: ExportContext) -> None:
        for subdir in ("chapter", "sequential", "vertical", "html", "video", "static"):
            (course_dir / subdir).mkdir(parents=True, exist_ok=True)

        for section in context.sections:
            sequential_map = self._build_sequential_map(section)
            self._write_chapter(course_dir, section, sequential_map)
            for sequential_url, entry in sequential_map.items():
                self._write_sequential(
                    course_dir,
                    sequential_url,
                    entry["display_name"],
                    entry["verticals"],
                )
            for module in section.modules:
                rendered = self._render_module(module, context)
                self._write_vertical(course_dir, module, rendered, context)

    def _build_sequential_map(self, section: SectionDefinition) -> OrderedDict[str, dict]:
        sequentials: OrderedDict[str, dict] = OrderedDict()
        for module in section.modules:
            display_name = module.subsection_label or module.display_name
            if module.sequential_url not in sequentials:
                sequentials[module.sequential_url] = {"display_name": display_name, "verticals": []}
            sequentials[module.sequential_url]["verticals"].append(module.vertical_url)
        return sequentials

    def _write_chapter(
        self, course_dir: Path, section: SectionDefinition, sequential_map: OrderedDict[str, dict]
    ) -> None:
        chapter_node = Element("chapter", {"display_name": section.display_name})
        for sequential_url in sequential_map:
            chapter_node.append(Element("sequential", {"url_name": sequential_url}))
        ElementTree(chapter_node).write(
            course_dir / "chapter" / f"{section.chapter_url}.xml", encoding="utf-8", xml_declaration=False
        )

    def _write_sequential(
        self, course_dir: Path, sequential_url: str, display_name: Optional[str], vertical_urls: List[str]
    ) -> None:
        sequential_node = Element(
            "sequential",
            {"display_name": display_name or "Unit"},
        )
        for vertical_url in vertical_urls:
            SubElement(sequential_node, "vertical", {"url_name": vertical_url})
        ElementTree(sequential_node).write(
            course_dir / "sequential" / f"{sequential_url}.xml",
            encoding="utf-8",
            xml_declaration=False,
        )

    def _write_vertical(
        self, course_dir: Path, module: SectionModule, rendered: RenderedModule, context: ExportContext
    ) -> None:
        vertical_node = Element(
            "vertical",
            {"display_name": module.display_name or "Unit"},
        )
        if rendered.kind == "video" and rendered.media_asset:
            video_child = Element(
                "video",
                {
                    "url_name": module.html_url,
                    "display_name": rendered.display_name,
                },
            )
            vertical_node.append(video_child)
            self._write_video_file(course_dir, module, rendered, context)
        elif rendered.kind == "problem" and rendered.problem_body:
            problem_child = Element(
                "problem",
                {
                    "url_name": module.html_url,
                },
            )
            vertical_node.append(problem_child)
            self._write_problem_file(course_dir, module, rendered)
        else:
            html_body = rendered.html_body or f"<p>{rendered.display_name}</p>"
            html_child = Element(
                "html",
                {
                    "filename": module.html_url,
                    "display_name": rendered.display_name,
                },
            )
            html_dir = course_dir / "html"
            html_path = html_dir / f"{module.html_url}.html"
            xml_path = html_dir / f"{module.html_url}.xml"
            html_path.write_text(html_body, encoding="utf-8")
            ElementTree(html_child).write(
                xml_path,
                encoding="utf-8",
                xml_declaration=False,
            )
            vertical_node.append(html_child)

        ElementTree(vertical_node).write(
            course_dir / "vertical" / f"{module.vertical_url}.xml",
            encoding="utf-8",
            xml_declaration=False,
        )

    def _render_module(self, module: SectionModule, context: ExportContext) -> RenderedModule:
        if module.activity and module.activity.media_files:
            renderer = next(
                (renderer for renderer in self._renderers if isinstance(renderer, MediaModuleRenderer)),
                MediaModuleRenderer(),
            )
            return renderer.render(module, context)
        renderer = self._renderer_for(module.module_type)
        return renderer.render(module, context)

    def _renderer_for(self, module_type: str) -> ModuleRenderer:
        normalized = module_type.lower() if module_type else ""
        for renderer in self._renderers:
            if renderer.supports(normalized):
                return renderer
        return TextModuleRenderer()

    def _write_video_file(
        self, course_dir: Path, module: SectionModule, rendered: RenderedModule, context: ExportContext
    ) -> None:
        media_asset = rendered.media_asset
        if not media_asset:
            return
        static_dir = course_dir / "static"
        static_dir.mkdir(parents=True, exist_ok=True)
        destination = static_dir / media_asset.filename
        if not destination.exists():
            source = context.source_dir / "files" / media_asset.contenthash[:2] / media_asset.contenthash
            if source.exists():
                shutil.copyfile(source, destination)

        if media_asset not in context.video_assets:
            context.video_assets.append(media_asset)

        video_dir = course_dir / "video"
        video_dir.mkdir(parents=True, exist_ok=True)
        video_path = video_dir / f"{module.html_url}.xml"
        html5_sources = json.dumps([f"/static/{media_asset.filename}"])
        video_attrs = {
            "url_name": module.html_url,
            "display_name": rendered.display_name,
            "edx_video_id": str(uuid.uuid4()),
            "start_time": "00:00:00",
            "end_time": "00:00:00",
            "track": "",
            "html5_sources": html5_sources,
            "download_video": "true",
            "download_track": "false",
        }
        video_element = Element("video", video_attrs)
        source_elem = Element("source", {"src": f"/static/{media_asset.filename}"})
        video_element.append(source_elem)
        video_element.append(
            Element(
                "video_asset",
                {"client_video_id": "Imported media", "duration": "0.0", "image": ""},
            )
        )
        ElementTree(video_element).write(video_path, encoding="utf-8", xml_declaration=False)

    def _write_problem_file(
        self, course_dir: Path, module: SectionModule, rendered: RenderedModule
    ) -> None:
        problem_body = rendered.problem_body
        if not problem_body:
            return
        problem_dir = course_dir / "problem"
        problem_dir.mkdir(parents=True, exist_ok=True)
        problem_path = problem_dir / f"{module.html_url}.xml"
        problem_path.write_text(problem_body, encoding="utf-8")


class PolicyWriter(ExportStep):
    def execute(self, course_dir: Path, context: ExportContext) -> None:
        policies_dir = course_dir / "policies"
        policies_dir.mkdir(parents=True, exist_ok=True)
        entry = {
            "name": context.metadata.full_name,
            "display_name": context.metadata.full_name or context.metadata.short_name,
            "origin": context.metadata.original_wwwroot,
            "moodle_version": context.metadata.moodle_version,
            "backup_file": context.metadata.backup_name,
        }
        if context.metadata.course_image_filename:
            entry["course_image"] = context.metadata.course_image_filename
            entry["banner_image"] = f"/static/{context.metadata.course_image_filename}"

        policy = {
            f"course/{context.metadata.org}:{context.metadata.run}": entry
        }
        with open(policies_dir / "policy.json", "w", encoding="utf-8") as handle:
            json.dump(policy, handle, indent=2)


class InfoWriter(ExportStep):
    def execute(self, course_dir: Path, context: ExportContext) -> None:
        info_dir = course_dir / "info"
        info_dir.mkdir(parents=True, exist_ok=True)
        target = info_dir / "updates.html"
        if (context.source_dir / "updates.html").exists():
            shutil.copyfile(context.source_dir / "updates.html", target)
        else:
            ElementTree(Element("ol")).write(target, encoding="utf-8")


class AboutWriter(ExportStep):
    _templates: dict[str, Callable[[CourseMetadata], str]] = {
        "title.html": lambda metadata: metadata.full_name or metadata.short_name or "",
        "subtitle.html": lambda metadata: metadata.short_name or metadata.full_name or "",
        "short_description.html": lambda metadata: "",
        "description.html": lambda metadata: "",
        "about_sidebar_html.html": lambda metadata: "",
        "duration.html": lambda metadata: "",
        "entrance_exam_enabled.html": lambda metadata: "false",
        "entrance_exam_id.html": lambda metadata: "",
        "entrance_exam_minimum_score_pct.html": lambda metadata: "",
        "overview.html": lambda metadata: (
            AboutWriter._render_overview(metadata)
        ),
    }

    def execute(self, course_dir: Path, context: ExportContext) -> None:
        about_dir = course_dir / "about"
        about_dir.mkdir(parents=True, exist_ok=True)
        for filename, renderer in self._templates.items():
            value = renderer(context.metadata)
            (about_dir / filename).write_text(value or "", encoding="utf-8")

    @staticmethod
    def _render_overview(metadata: CourseMetadata) -> str:
        if metadata.summary:
            return (
                "<section class=\"about\"><h2>About This Course</h2>"
                f"{metadata.summary}</section>"
            )
        return (
            "<section class=\"about\"><h2>About This Course</h2>"
            f"<p>Converted from the Moodle backup for {metadata.full_name or metadata.short_name}."
            "</p></section>"
        )


class AssetsWriter(ExportStep):
    def execute(self, course_dir: Path, context: ExportContext) -> None:
        assets_dir = course_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        (assets_dir / "assets.xml").write_text("<assets/>", encoding="utf-8")


class CourseImageWriter(ExportStep):
    def execute(self, course_dir: Path, context: ExportContext) -> None:
        metadata = context.metadata
        filename = metadata.course_image_filename
        image_hash = metadata.course_image_hash
        if not filename or not image_hash or len(image_hash) < 2:
            return

        source = context.source_dir / "files" / image_hash[:2] / image_hash
        if not source.exists():
            logger.warning(
                "Course image %s (hash %s) referenced by Moodle backup missing at %s",
                filename,
                image_hash,
                source,
            )
            return

        static_dir = course_dir / "static"
        static_dir.mkdir(parents=True, exist_ok=True)
        destination = static_dir / filename
        shutil.copyfile(source, destination)

        self._write_asset_entry(course_dir, metadata, filename, destination)

    def _write_asset_entry(self, course_dir: Path, metadata: CourseMetadata, filename: str, file_path: Path) -> None:
        policy_dir = course_dir / "policies"
        assets_path, assets_data = _load_assets_json(policy_dir)
        assets_data[filename] = self._build_asset_entry(metadata, filename, file_path)
        _write_assets_json(assets_path, assets_data)

    def _build_asset_entry(self, metadata: CourseMetadata, filename: str, file_path: Path) -> dict:
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        md5 = _compute_md5(file_path)

        return {
            "contentType": content_type,
            "content_son": {
                "category": "asset",
                "course": metadata.course,
                "name": filename,
                "org": metadata.org,
                "revision": None,
                "run": metadata.run,
                "tag": "c4x",
            },
            "custom_md5": md5,
            "displayname": filename,
            "filename": f"asset-v1:{metadata.org}+{metadata.course}+{metadata.run}+type@asset+block@{filename}",
            "import_path": filename,
            "locked": False,
            "thumbnail_location": ["c4x", metadata.org, metadata.run, "thumbnail", filename, None],
        }


class VideoAssetWriter(ExportStep):
    def execute(self, course_dir: Path, context: ExportContext) -> None:
        if not context.video_assets:
            return
        policy_dir = course_dir / "policies"
        assets_path, assets_data = _load_assets_json(policy_dir)
        for media_asset in context.video_assets:
            if media_asset.filename in assets_data:
                continue
            static_file = course_dir / "static" / media_asset.filename
            if not static_file.exists():
                continue
            assets_data[media_asset.filename] = self._build_video_entry(
                context.metadata, media_asset.filename, static_file
            )
        _write_assets_json(assets_path, assets_data)

    def _build_video_entry(self, metadata: CourseMetadata, filename: str, file_path: Path) -> dict:
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        md5 = _compute_md5(file_path)
        return {
            "contentType": content_type,
            "content_son": {
                "category": "asset",
                "course": metadata.course,
                "name": filename,
                "org": metadata.org,
                "revision": None,
                "run": metadata.run,
                "tag": "c4x",
            },
            "custom_md5": md5,
            "displayname": filename,
            "filename": f"asset-v1:{metadata.org}+{metadata.course}+{metadata.run}+type@asset+block@{filename}",
            "import_path": filename,
            "locked": False,
            "thumbnail_location": ["c4x", metadata.org, metadata.run, "thumbnail", filename, None],
        }



COURSE_EXCLUDE_FILES = {
    "calendar.xml",
    "comments.xml",
    "competencies.xml",
    "completiondefaults.xml",
    "contentbank.xml",
    "course.xml",
    "enrolments.xml",
    "filters.xml",
    "inforef.xml",
    "roles.xml",
}


class PayloadCopyWriter(ExportStep):
    def execute(self, course_dir: Path, context: ExportContext) -> None:
        for folder in ("course","assests"):
            src = context.source_dir / folder
            if src.exists():
                if folder == "course":
                    shutil.copytree(
                        src,
                        course_dir / folder,
                        dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*COURSE_EXCLUDE_FILES),
                    )
                else:
                    shutil.copytree(src, course_dir / folder, dirs_exist_ok=True)
