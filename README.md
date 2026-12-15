# Rekordbox Phrases to Memory Cues

## Prerequisites

### Clone with the UI kit submodule

The GUI is built with PyQt6. The shared Qt theme and widgets (`qt_ui_kit`) live in the
`tkinter-ui-kit` submodule (`libs/tkinter-ui-kit`):

    git clone --recurse-submodules <this repo>
    # or, in an existing clone:
    git submodule update --init

Then install dependencies with `pip install -r requirements.txt`. It installs PyQt6 and the
kit in editable mode with its Qt extra (`pip install -e "./libs/tkinter-ui-kit[qt]"`).
`app.py` also finds the kit in the submodule when it was not pip-installed.

Before running the application, make sure you complete the following setup steps:

### Configure the .env file

Create and configure the .env file with the required settings for your environment before launching the application.

The Rekordbox XML defaults to `Desktop/rekordbox.xml` in your home folder.
Set `REKORDBOX_COLLECTION_TRACKS_XML_FILE_PATH` in `.env` to use another file.

For Dropbox-synced Rekordbox collections, internal `/contents_...` paths are
first resolved against `REKORDBOX_DROPBOX_DIR`. Set `REKORDBOX_CLOUD_ROOT` in
`.env` to provide an additional root containing the `contents_...` directories;
otherwise, the additional root is inferred from the XML location.
Files must be available locally before they can be processed.

In **To 33RPM > Collection files**, drag the horizontal dividers to resize
the Processing, Rekordbox Collection, and Transformed Tracks sections.

### Install FFmpeg

FFmpeg is required for exporting .wav tracks correctly.

Download FFmpeg from the official website: https://ffmpeg.org/download.html
Install it on your system.
Ensure the ffmpeg executable is available in your system PATH.

You can verify the installation by running:

ffmpeg -version

If FFmpeg is correctly installed, version information will be displayed.

The Radio > Validation subtab requires `ffmpeg` and `ffprobe` on the VPS. It
recursively scans the configured remote folder, creates black-background MP4
files of at most two hours, and records successfully rendered tracks so later
validation runs only process newly pushed tracks. Generated videos are also
downloaded to the local user's `Downloads` directory.
