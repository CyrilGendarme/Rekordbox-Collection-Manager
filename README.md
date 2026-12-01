# Rekordbox Phrases to Memory Cues

## Prerequisites

### Clone with the UI kit submodule

The shared Tkinter theme and widgets live in the `tkinter-ui-kit` submodule (`libs/tkinter-ui-kit`):

    git clone --recurse-submodules <this repo>
    # or, in an existing clone:
    git submodule update --init

Then install dependencies with `pip install -r requirements.txt` (installs the kit in editable mode).

Before running the application, make sure you complete the following setup steps:

### Configure the .env file

Create and configure the .env file with the required settings for your environment before launching the application.

### Install FFmpeg

FFmpeg is required for exporting .wav tracks correctly.

Download FFmpeg from the official website: https://ffmpeg.org/download.html
Install it on your system.
Ensure the ffmpeg executable is available in your system PATH.

You can verify the installation by running:

ffmpeg -version

If FFmpeg is correctly installed, version information will be displayed.
