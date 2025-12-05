"""Metadata providers for the Moodle → OLX conversion."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, Tuple
import xml.etree.ElementTree as ET

import logging

from .utils import (
    clean_null_token,
    fallback_name,
    format_optional_timestamp,
    slugify,
    unescape_html,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CourseMetadata:
    short_name: str
    full_name: str
    org: str
    course: str
    run: str
    url_name: str
    export_name: str
    backup_name: str
    start_date: Optional[str]
    end_date: Optional[str]
    moodle_version: str
    original_wwwroot: str
    summary: Optional[str] = None
    course_image_filename: Optional[str] = None
    course_image_hash: Optional[str] = None

    def update(self, overrides: Dict[str, Optional[str]]) -> "CourseMetadata":
        data = self.__dict__.copy()
        for key, value in overrides.items():
            if value:
                data[key] = value
        data["export_name"] = f"{data['org']}_{data['course']}_{data['run']}"
        return CourseMetadata(**data)


class MetadataProvider(ABC):
    """Defines how metadata for the exported OLX should be obtained."""

    @abstractmethod
    def extract(self, source_dir: Path) -> CourseMetadata:
        ...


class CourseXmlOverrideProvider:
    """Reads overrides from `course/course.xml` when present."""

    def extract(self, source_dir: Path) -> Dict[str, Optional[str]]:
        course_xml = source_dir / "course" / "course.xml"
        if not course_xml.exists():
            return {}
        try:
            tree = ET.parse(course_xml)
        except (ET.ParseError, OSError):
            return {}

        root = tree.getroot()
        shortname = clean_null_token(root.findtext("shortname")) or ""
        fullname = clean_null_token(root.findtext("fullname")) or shortname
        return {
            "org": root.get("org") or "",
            "course": root.get("course") or slugify(shortname) or root.get("url_name") or "",
            "run": root.get("run") or root.get("url_name") or "",
            "url_name": root.get("url_name") or shortname,
            "short_name": shortname,
            "full_name": fullname,
            "start_date": format_optional_timestamp(root.findtext("startdate")),
            "end_date": format_optional_timestamp(root.findtext("enddate")),
            "summary": unescape_html(clean_null_token(root.findtext("summary"))),
        }


class MoodleBackupMetadataProvider(MetadataProvider):
    """Extracts metadata from `moodle_backup.xml` with fallback defaults."""

    def __init__(self, override_provider: Optional[CourseXmlOverrideProvider] = None):
        self._override_provider = override_provider or CourseXmlOverrideProvider()

    def extract(self, source_dir: Path) -> CourseMetadata:
        override_values = self._override_provider.extract(source_dir)
        metadata = self._parse_backup(source_dir)
        if override_values:
            metadata = metadata.update(override_values)
        return metadata

    def _parse_backup(self, source_dir: Path) -> CourseMetadata:
        metadata_path = source_dir / "moodle_backup.xml"
        if not metadata_path.exists():
            logger.warning("moodle_backup.xml not found in %s, falling back to defaults", source_dir)
            return self._default_metadata(source_dir)

        try:
            tree = ET.parse(metadata_path)
        except (ET.ParseError, OSError):
            return self._default_metadata(source_dir)
        information = tree.getroot().find("information")
        if information is None:
            raise ValueError("moodle_backup.xml is missing the <information> block")

        shortname = clean_null_token(information.findtext("original_course_shortname")) or fallback_name(
            source_dir
        )
        fullname = clean_null_token(information.findtext("original_course_fullname")) or shortname
        original_wwwroot = clean_null_token(information.findtext("original_wwwroot")) or ""
        org = slugify(original_wwwroot or source_dir.name or "moodle")

        backup_date = clean_null_token(information.findtext("backup_date"))
        run = self._format_run_identifier(backup_date)

        start_date = format_optional_timestamp(information.findtext("original_course_startdate"))
        end_date = format_optional_timestamp(information.findtext("original_course_enddate"))
        slugged_course = slugify(shortname)

        image_name, image_hash = self._extract_course_image_info(source_dir)

        payload = {
            "short_name": shortname,
            "full_name": fullname,
            "org": org,
            "course": slugged_course,
            "run": run,
            "url_name": slugged_course,
            "export_name": f"{org}_{slugged_course}_{run}",
            "backup_name": clean_null_token(information.findtext("name")) or "",
            "start_date": start_date,
            "end_date": end_date,
            "moodle_version": clean_null_token(information.findtext("moodle_version")) or "",
            "original_wwwroot": original_wwwroot,
            "summary": None,
            "course_image_filename": image_name,
            "course_image_hash": image_hash,
        }
        return CourseMetadata(**payload)

    def _default_metadata(self, source_dir: Path) -> CourseMetadata:
        slugged = slugify(source_dir.name)
        now = datetime.now(tz=timezone.utc).strftime("%Y%m%d%H%M%S")
        payload = {
            "short_name": source_dir.name,
            "full_name": source_dir.name,
            "org": slugged or "moodle",
            "course": slugged,
            "run": now,
            "url_name": slugged,
            "export_name": f"{slugged or 'moodle'}_{slugged}_{now}",
            "backup_name": "",
            "start_date": None,
            "end_date": None,
            "moodle_version": "",
            "original_wwwroot": "",
            "summary": None,
            "course_image_filename": None,
            "course_image_hash": None,
        }
        return CourseMetadata(**payload)

    def _format_run_identifier(self, backup_date: Optional[str]) -> str:
        if not backup_date:
            return datetime.now(tz=timezone.utc).strftime("%Y%m%d%H%M%S")
        try:
            epoch = int(backup_date)
            return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y%m%d%H%M%S")
        except (ValueError, OSError):
            return datetime.now(tz=timezone.utc).strftime("%Y%m%d%H%M%S")

    def _extract_course_image_info(self, source_dir: Path) -> Tuple[Optional[str], Optional[str]]:
        files_xml = source_dir / "files.xml"
        if not files_xml.exists():
            return None, None
        try:
            tree = ET.parse(files_xml)
        except (ET.ParseError, OSError):
            return None, None

        root = tree.getroot()
        for file_elem in root.findall("file"):
            component = clean_null_token(file_elem.findtext("component"))
            filearea = clean_null_token(file_elem.findtext("filearea"))
            filename = clean_null_token(file_elem.findtext("filename"))
            contenthash = clean_null_token(file_elem.findtext("contenthash"))
            if component == "course" and filearea == "overviewfiles" and filename and contenthash:
                return filename, contenthash
        return None, None
