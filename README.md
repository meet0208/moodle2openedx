# MBZ → OLX Converter (basic)

This simple helper takes a Moodle `.mbz` backup directory (or the zipped `.mbz`)
and stages a minimal Open edX export tree so that it can be compressed into an OLX
tarball. It now inspects the Moodle `sections/` and `activities/` folders, builds a
chapter→sequential→vertical tree per section, and emits the missing `chapter/`,
`sequential/`, `vertical/`, and `html/` files so CMS sees real subsections and units
(including SCORM activities). SCORM packages are extracted into `static/scorm/<module>/`
and the generated HTML nodes embed them via an iframe so the unit appears after import.
The converter prefers metadata from `course/course.xml` (falling back to
`moodle_backup.xml` or directory defaults) and still copies `info/`, `activities/`,
`sections/`, `course/`, and `files/` before compressing; the script keeps working even
if the Moodle backup metadata files are absent.

### Usage

```bash
python3 mbx_to_olx_converter/mbz_to_olx.py \
  mbx_to_olx_converter/backup-moodle2-course-7-test123-20251204-1337 \
  -o mbx_to_olx_converter/test.olx.tar.gz
```

The solver stages the export in a temporary directory and mirrors how
`cms/djangoapps/contentstore/tasks.create_export_tarball` creates the course folder
before calling `tarfile.open(..., mode='w:gz')` to produce the OLX archive. The tarball
will contain a single top-level folder named like `org_course_run`.

### Installation

```bash
# create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate

# install the package and its dependencies in editable mode (registers `mbz-to-olx`)
pip install -e .
```

### Streamlit launcher

```bash
streamlit run mbx_to_olx_converter/streamlit_app.py
```

### Moodle backup notes

If the Moodle backup stalls showing "loading" on the website, run the following from the host to trigger it inside a Docker-based Moodle stack:

```
bin/moodle-docker-compose exec -u www-data webserver php admin/cli/backup.php --courseid=<course_id>> --destination=/moodle/backup/
```

Remove `--destination` if the folder does not exist, or create it before running the command.
