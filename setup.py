from __future__ import annotations

from pathlib import Path

from setuptools import find_packages, setup

HERE = Path(__file__).resolve().parent

long_description = (HERE / "README.md").read_text(encoding="utf-8")

requirements = [
    line.strip()
    for line in (HERE / "requirements.txt").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.strip().startswith("#")
]

setup(
    name="mbz-to-olx-converter",
    version="0.0.1",
    description="Convert Moodle MBZ backups into lightweight Open edX OLX tar exports.",
    long_description=long_description,
    long_description_content_type="text/markdown",
    author="Meet Boghani",
    author_email="m.boghani@abstract-technology.de",
    packages=find_packages(include=["mbx_to_olx_converter", "mbx_to_olx_converter.*"]),
    python_requires=">=3.11",
    install_requires=requirements,
    entry_points={
        "console_scripts": [
            "mbz-to-olx=mbx_to_olx_converter.mbz_to_olx:main",
        ],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3 :: Only",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
        "Intended Audience :: Developers",
    ],
    include_package_data=True,
    zip_safe=False,
)
