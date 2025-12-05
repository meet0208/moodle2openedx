"""Section and activity parsing logic for the converter."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import unquote
import xml.etree.ElementTree as ET

from .utils import clean_null_token, slugify, unescape_html


class ModuleActivity:
    def __init__(
        self,
        module_id: str,
        module_type: str,
        display_name: str,
        description: Optional[str],
        media_files: Optional[List["ModuleMedia"]],
        section_id: Optional[str] = None,
        section_number: Optional[int] = None,
        subsection_id: Optional[str] = None,
        scorm_hash: Optional[str] = None,
        scorm_reference: Optional[str] = None,
        scorm_zip: Optional[Path] = None,
        choice_question: Optional["ChoiceQuestion"] = None,
        subsection_block_id: Optional[str] = None,
    ) -> None:
        self.module_id = module_id
        self.module_type = module_type
        self.display_name = display_name
        self.scorm_hash = scorm_hash
        self.scorm_reference = scorm_reference
        self.scorm_zip = scorm_zip
        self.description = description
        self.section_id = section_id
        self.section_number = section_number
        self.subsection_id = subsection_id
        self.subsection_name: Optional[str] = None
        self.is_subsection_first: bool = False
        self.media_files: List["ModuleMedia"] = media_files or []
        self.choice_question: Optional["ChoiceQuestion"] = choice_question
        self.subsection_block_id: Optional[str] = subsection_block_id


@dataclass
class ModuleMedia:
    filename: str
    contenthash: str


@dataclass
class ChoiceOption:
    option_id: str
    text: str


@dataclass
class ChoiceQuestion:
    display_name: str
    question_html: str
    allow_multiple: bool
    options: List[ChoiceOption]
    correct_option_ids: Set[str]


class SectionModule:
    def __init__(
        self,
        module_id: str,
        display_name: str,
        module_type: str,
        sequential_url: str,
        vertical_url: str,
        html_url: str,
        activity: Optional[ModuleActivity],
        subsection_label: Optional[str] = None,
    ) -> None:
        self.module_id = module_id
        self.display_name = display_name
        self.module_type = module_type
        self.sequential_url = sequential_url
        self.vertical_url = vertical_url
        self.html_url = html_url
        self.activity = activity
        self.subsection_label = subsection_label


class SectionDefinition:
    def __init__(
        self,
        section_id: str,
        number: Optional[int],
        display_name: str,
        summary: str,
        chapter_url: str,
        module_ids: List[str],
    ) -> None:
        self.section_id = section_id
        self.number = number
        self.display_name = display_name
        self.summary = summary
        self.chapter_url = chapter_url
        self.module_ids = module_ids
        self.modules: List[SectionModule] = []


class _RawSection:
    def __init__(
        self,
        section_id: str,
        number: Optional[int],
        name: Optional[str],
        summary: str,
        chapter_url: str,
        module_ids: List[str],
        component: Optional[str],
        itemid: Optional[str],
    ) -> None:
        self.section_id = section_id
        self.number = number
        self.name = name
        self.summary = summary
        self.chapter_url = chapter_url
        self.module_ids = module_ids
        self.component = component
        self.itemid = itemid


class SectionPlanner:
    """Reconstructs the chapter→sequential→vertical tree."""

    _SKIP_MODULE_TYPES: Set[str] = set()

    def plan(self, source_dir: Path) -> List[SectionDefinition]:
        activities = self._load_activities(source_dir)
        sections = self._load_sections(source_dir, activities)
        return self._attach_modules(sections, activities)

    def _load_sections(self, source_dir: Path, activities: Dict[str, ModuleActivity]) -> List[SectionDefinition]:
        sections_dir = source_dir / "sections"
        if not sections_dir.exists():
            return [self._default_section()]

        raw_sections: List[_RawSection] = []
        for idx, entry in enumerate(sorted(sections_dir.iterdir(), key=lambda path: path.name), start=1):
            xml_path = entry / "section.xml" if entry.is_dir() else entry
            if not xml_path.exists():
                continue
            try:
                tree = ET.parse(xml_path)
            except ET.ParseError:
                continue
            root = tree.getroot()
            number = clean_null_token(root.findtext("number"))
            name = clean_null_token(root.findtext("name"))
            summary = clean_null_token(root.findtext("summary")) or ""
            sequence = clean_null_token(root.findtext("sequence")) or ""
            module_ids = [item.strip() for item in sequence.split(",") if item.strip()]
            component = clean_null_token(root.findtext("component"))
            itemid = clean_null_token(root.findtext("itemid"))
            chapter_slug = slugify(name or f"section-{idx}")
            raw_sections.append(
                _RawSection(
                    section_id=entry.name,
                    number=int(number) if number and number.isdigit() else idx - 1,
                    name=name,
                    summary=summary,
                    chapter_url=chapter_slug,
                    module_ids=module_ids,
                    component=component,
                    itemid=itemid,
                )
            )
        if not raw_sections:
            return [self._default_section()]

        subsection_by_itemid = {
            section.itemid: section
            for section in raw_sections
            if section.component == "mod_subsection" and section.itemid
        }
        mod_subsection_expansions: Dict[str, List[str]] = {}
        subsection_members: Dict[str, Tuple[str, bool, str]] = {}
        for module_id, activity in activities.items():
            if activity.module_type != "subsection" or not activity.subsection_id:
                continue
            subsection_entry = subsection_by_itemid.get(activity.subsection_id)
            if not subsection_entry:
                continue
            mod_subsection_expansions[module_id] = subsection_entry.module_ids
            subsection_name = activity.subsection_name or subsection_entry.name or f"Subsection {subsection_entry.number or 0}"
            for idx, child_module_id in enumerate(subsection_entry.module_ids):
                block_id = subsection_entry.section_id or f"subsection-{subsection_entry.number or idx}"
                subsection_members[child_module_id] = (subsection_name, idx == 0, block_id)

        for module_id, (name, first, block_id) in subsection_members.items():
            activity = activities.get(module_id)
            if activity:
                activity.subsection_name = name
                activity.is_subsection_first = first
                activity.subsection_block_id = block_id

        final_sections: List[SectionDefinition] = []
        non_subsections = [s for s in raw_sections if s.component != "mod_subsection"]
        if not non_subsections:
            return [self._default_section()]

        sections_with_subsections: Set[str] = set()
        for position, section in enumerate(sorted(non_subsections, key=lambda value: value.number or 0), start=1):
            expanded_module_ids: List[str] = []
            had_subsection = False
            for module_id in section.module_ids:
                expanded = mod_subsection_expansions.get(module_id)
                if expanded:
                    expanded_module_ids.extend(expanded)
                    had_subsection = True
                else:
                    expanded_module_ids.append(module_id)
            filtered_module_ids = self._filter_module_ids(expanded_module_ids, activities)
            if had_subsection:
                sections_with_subsections.add(section.section_id)
            display_name = section.name or self._fallback_section_name(section, sections_with_subsections)
            chapter_slug = slugify(display_name or f"section-{position}")
            final_sections.append(
                SectionDefinition(
                    section_id=section.section_id,
                    number=section.number,
                    display_name=display_name,
                    summary=section.summary,
                    chapter_url=chapter_slug,
                    module_ids=filtered_module_ids,
                )
            )
        return final_sections

    def _default_section(self) -> SectionDefinition:
        return SectionDefinition(
            section_id="default",
            number=0,
            display_name="Section 1",
            summary="Auto-generated section",
            chapter_url="section-1",
            module_ids=[],
        )

    def _fallback_section_name(self, section: _RawSection, section_ids_with_subsections: Set[str]) -> str:
        if section.number == 0:
            return "General"
        if section.section_id and section.section_id in section_ids_with_subsections:
            return "New section"
        if section.number is not None:
            return f"Section {section.number + 1}"
        return "Section"

    def _filter_module_ids(self, module_ids: List[str], activities: Dict[str, ModuleActivity]) -> List[str]:
        filtered: List[str] = []
        for module_id in module_ids:
            activity = activities.get(module_id)
            if activity and activity.module_type in self._SKIP_MODULE_TYPES:
                continue
            filtered.append(module_id)
        return filtered

    def _load_activities(self, source_dir: Path) -> Dict[str, ModuleActivity]:
        activities_dir = source_dir / "activities"
        activities: Dict[str, ModuleActivity] = {}
        if not activities_dir.exists():
            return activities

        files_map, filename_map = self._load_files_map(source_dir)

        for activity_path in activities_dir.iterdir():
            module_file = activity_path / "module.xml"
            if not module_file.exists():
                continue
            try:
                tree = ET.parse(module_file)
            except ET.ParseError:
                continue
            root = tree.getroot()
            module_id = (
                root.attrib.get("moduleid")
                or root.findtext("moduleid")
                or root.attrib.get("id")
                or activity_path.name.split("_")[-1]
            )
            module_type = root.findtext("modulename") or "unknown"
            display_name = module_type.title()
            description = self._extract_description(root)
            section_id = clean_null_token(root.findtext("sectionid"))
            section_number_token = clean_null_token(root.findtext("sectionnumber"))
            section_number = int(section_number_token) if section_number_token and section_number_token.isdigit() else None

            metadata_description: Optional[str] = None
            for candidate in sorted(activity_path.glob("*.xml")):
                if candidate.name in {"module.xml", "scorm.xml"}:
                    continue
                try:
                    metadata_tree = ET.parse(candidate)
                except ET.ParseError:
                    continue
                metadata_root = metadata_tree.getroot()
                name = clean_null_token(metadata_root.findtext(".//name"))
                if name:
                    display_name = name
                metadata_description = metadata_description or self._extract_description(metadata_root)

            scorm_zip = None
            scorm_reference = None
            scorm_hash = None
            scorm_file = activity_path / "scorm.xml"
            if scorm_file.exists():
                try:
                    scorm_tree = ET.parse(scorm_file)
                except ET.ParseError:
                    scorm_tree = None
                if scorm_tree is not None:
                    scorm_root = scorm_tree.getroot()
                    scorm_elem = scorm_root.find("scorm")
                    if scorm_elem is not None:
                        scorm_hash = clean_null_token(scorm_elem.findtext("sha1hash"))
                        scorm_reference = clean_null_token(scorm_elem.findtext("reference"))
                        if scorm_hash:
                            scorm_zip = self._find_moodle_file(source_dir, scorm_hash)
                            module_type = "scorm"
                        scorm_name = clean_null_token(scorm_elem.findtext("name"))
                        if scorm_name:
                            display_name = scorm_name

            subsection_name: Optional[str] = None
            subsection_id: Optional[str] = None
            if module_type == "subsection":
                subsection_file = activity_path / "subsection.xml"
                if subsection_file.exists():
                    try:
                        subsection_tree = ET.parse(subsection_file)
                    except ET.ParseError:
                        subsection_tree = None
                    if subsection_tree is not None:
                        subsection_root = subsection_tree.getroot()
                        subsection_element = subsection_root.find("subsection")
                        if subsection_element is not None:
                            subsection_name = clean_null_token(subsection_element.findtext("name"))
                            subsection_id = clean_null_token(subsection_element.get("id"))

            text_description = description or metadata_description
            choice_question = self._parse_choice_question(activity_path)
            media_files = self._collect_media_files(text_description, module_type, files_map, filename_map)
            activities[module_id] = ModuleActivity(
                module_id=module_id,
                module_type=module_type,
                display_name=display_name,
                description=text_description,
                media_files=media_files,
                section_id=section_id,
                section_number=section_number,
                subsection_id=subsection_id,
                scorm_hash=scorm_hash,
                scorm_reference=scorm_reference,
                scorm_zip=scorm_zip,
                choice_question=choice_question,
            )
            if subsection_name:
                activities[module_id].subsection_name = subsection_name
        return activities

    def _attach_modules(self, sections: List[SectionDefinition], activities: Dict[str, ModuleActivity]) -> List[SectionDefinition]:
        for section in sections:
            modules: List[SectionModule] = []
            for idx, module_id in enumerate(section.module_ids, start=1):
                module_activity = activities.get(module_id)
                if module_activity and module_activity.subsection_block_id:
                    sequential_slug = slugify(f"{section.chapter_url}-{module_activity.subsection_block_id}")
                else:
                    sequential_slug = slugify(f"{section.chapter_url}-{module_id}-{idx}")
                module_slug = slugify(f"{section.chapter_url}-{module_id}-{idx}")
                sequential_url = f"{sequential_slug}-seq"
                vertical_url = f"{module_slug}-vertical"
                html_url = f"{module_slug}-html"
                display_name = f"Module {module_id}"
                module_type = "unknown"
                subsection_label = None
                if module_activity:
                    module_type = module_activity.module_type
                    display_name = module_activity.display_name or display_name
                    if module_activity.subsection_name and module_activity.is_subsection_first:
                        subsection_label = module_activity.subsection_name
                modules.append(
                    SectionModule(
                        module_id=module_id,
                        display_name=display_name,
                        module_type=module_type,
                        sequential_url=sequential_url,
                        vertical_url=vertical_url,
                        html_url=html_url,
                        activity=module_activity,
                        subsection_label=subsection_label,
                    )
                )
            section.modules = modules
        return sections

    def _find_moodle_file(self, source_dir: Path, hash_value: str) -> Optional[Path]:
        candidate = source_dir / "files" / hash_value[:2] / hash_value
        if candidate.exists():
            return candidate
        return None

    def _extract_description(self, element: ET.Element) -> Optional[str]:
        for intro in element.findall(".//intro"):
            text = unescape_html(clean_null_token(intro.text))
            if text:
                return text
        for summary_elem in element.findall(".//summary"):
            text = unescape_html(clean_null_token(summary_elem.text))
            if text:
                return text
        return None

    def _parse_choice_question(self, activity_path: Path) -> Optional[ChoiceQuestion]:
        choice_file = activity_path / "choice.xml"
        if not choice_file.exists():
            return None
        try:
            tree = ET.parse(choice_file)
        except ET.ParseError:
            return None
        root = tree.getroot()
        choice_element = root.find("choice")
        if choice_element is None:
            return None
        display_name = clean_null_token(choice_element.findtext("name")) or ""
        intro = clean_null_token(choice_element.findtext("intro"))
        question_html = unescape_html(intro) if intro else ""
        allow_multiple = self._token_to_bool(choice_element.findtext("allowmultiple"))
        options: List[ChoiceOption] = []
        for idx, option_elem in enumerate(choice_element.findall("options/option")):
            option_id = option_elem.attrib.get("id") or str(idx)
            text = clean_null_token(option_elem.findtext("text")) or ""
            options.append(ChoiceOption(option_id=option_id, text=unescape_html(text)))
        if not options:
            return None
        answers: List[str] = []
        for answer in choice_element.findall("answers/answer"):
            option_id = clean_null_token(answer.findtext("optionid"))
            if option_id:
                answers.append(option_id)
        correct_ids = self._determine_choice_correct_option_ids(answers, options, allow_multiple)
        return ChoiceQuestion(
            display_name=display_name,
            question_html=question_html,
            allow_multiple=allow_multiple,
            options=options,
            correct_option_ids=correct_ids,
        )

    def _token_to_bool(self, token: Optional[str]) -> bool:
        if not token:
            return False
        return token.strip().lower() in {"1", "true", "yes"}

    def _determine_choice_correct_option_ids(
        self, answers: List[str], options: List[ChoiceOption], allow_multiple: bool
    ) -> Set[str]:
        if not options:
            return set()
        order = {option.option_id: idx for idx, option in enumerate(options)}
        counts = Counter(option_id for option_id in answers if option_id in order)
        candidate_ids: List[str] = []
        if counts:
            highest = max(counts.values())
            candidate_ids = [opt_id for opt_id, count in counts.items() if count == highest]
            candidate_ids.sort(key=lambda opt_id: order.get(opt_id, 0))
        else:
            candidate_ids = [options[0].option_id]
        if not allow_multiple and candidate_ids:
            candidate_ids = [candidate_ids[0]]
        return {option_id for option_id in candidate_ids if option_id}

    def _load_files_map(
        self, source_dir: Path
    ) -> Tuple[Dict[Tuple[str, str, str], str], Dict[str, str]]:
        files_xml = source_dir / "files.xml"
        if not files_xml.exists():
            return {}, {}
        try:
            tree = ET.parse(files_xml)
        except (ET.ParseError, OSError):
            return {}, {}
        root = tree.getroot()
        files_map: Dict[Tuple[str, str, str], str] = {}
        filename_map: Dict[str, str] = {}
        for file_elem in root.findall("file"):
            component = clean_null_token(file_elem.findtext("component")) or ""
            filearea = clean_null_token(file_elem.findtext("filearea")) or ""
            filename = clean_null_token(file_elem.findtext("filename"))
            contenthash = clean_null_token(file_elem.findtext("contenthash"))
            if filename and contenthash:
                key = (component, filearea, filename)
                files_map[key] = contenthash
                if filename not in filename_map:
                    filename_map[filename] = contenthash
        return files_map, filename_map

    def _collect_media_files(
        self,
        description: Optional[str],
        module_type: str,
        files_map: Dict[Tuple[str, str, str], str],
        filename_map: Dict[str, str],
    ) -> List["ModuleMedia"]:
        if not description:
            return []
        matches = re.findall(r"@@PLUGINFILE@@/([^\"\'<>]+)", description)
        if not matches:
            return []

        component = f"mod_{module_type}"
        media_refs: List["ModuleMedia"] = []
        for raw in matches:
            filename = unquote(raw)
            key = (component, "intro", filename)
            contenthash = files_map.get(key) or filename_map.get(filename)
            if not contenthash:
                continue
            media_refs.append(ModuleMedia(filename=filename, contenthash=contenthash))
        return media_refs
