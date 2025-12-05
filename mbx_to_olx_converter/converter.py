"""Orchestrates extraction, staging, and archiving for the converter."""
from __future__ import annotations

import logging
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Optional

from .export import (
    ExportContext,
    ExportPipeline,
    CourseXmlWriter,
    SectionStructureWriter,
    PolicyWriter,
    InfoWriter,
    PayloadCopyWriter,
    AboutWriter,
    AssetsWriter,
    CourseImageWriter,
    VideoAssetWriter,
)
from .metadata import MetadataProvider, MoodleBackupMetadataProvider
from .sections import SectionPlanner

logger = logging.getLogger(__name__)


class MBZToOLXConverter:
    def __init__(
        self,
        metadata_provider: Optional[MetadataProvider] = None,
        planner: Optional[SectionPlanner] = None,
        pipeline: Optional[ExportPipeline] = None,
    ) -> None:
        self.metadata_provider = metadata_provider or MoodleBackupMetadataProvider()
        self.planner = planner or SectionPlanner()
        self.pipeline = pipeline or ExportPipeline(
            [
                CourseXmlWriter(),
                SectionStructureWriter(),
                AboutWriter(),
                AssetsWriter(),
                CourseImageWriter(),
                VideoAssetWriter(),
                PolicyWriter(),
                InfoWriter(),
                PayloadCopyWriter(),
            ]
        )

    def convert(self, source: Path, output: Path) -> Path:
        extracted_root: Path
        extraction: Optional[tempfile.TemporaryDirectory] = None

        try:
            if source.is_file():
                extraction = tempfile.TemporaryDirectory(prefix="mbz_extract_")
                if zipfile.is_zipfile(source):
                    with zipfile.ZipFile(source, "r") as archive:
                        archive.extractall(extraction.name)
                else:
                    with tarfile.open(source, "r:*") as archive:
                        archive.extractall(extraction.name)
                extracted_root = Path(extraction.name)
            else:
                extracted_root = source

            metadata = self.metadata_provider.extract(extracted_root)
            sections = self.planner.plan(extracted_root)

            with tempfile.TemporaryDirectory(prefix="mbz_to_olx_") as staging:
                staged_dir = Path(staging) / metadata.export_name
                context = ExportContext(metadata, sections, extracted_root)
                staged_dir.mkdir(parents=True, exist_ok=True)
                self.pipeline.run(staged_dir, context)
                output.parent.mkdir(parents=True, exist_ok=True)
                with tarfile.open(output, "w:gz") as archive:
                    archive.add(staged_dir, arcname=staged_dir.name)
            logger.info("created OLX archive at %s", output)
            return output
        except (zipfile.BadZipFile, tarfile.TarError) as exc:
            raise RuntimeError("Unable to extract MBZ archive") from exc
        finally:
            if extraction:
                extraction.cleanup()
