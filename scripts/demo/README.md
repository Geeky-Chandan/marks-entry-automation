# Recording the demo video

Three scripts reproduce the demo video, the README GIF and the screenshots.

1. Start a fresh stack on the extension's ports (backend `:8000`, mock portal `:9000`) with scratch databases, and build the web app (`cd frontend && npx vite build`).
2. `python scripts/demo/prepare_demo.py --base http://127.0.0.1:8000 --portal http://127.0.0.1:9000` loads a matched spreadsheet batch and a scanned messy paper sheet.
3. `python scripts/demo/record_demo.py --out <folder>` records each scene as its own `.webm` (Playwright, 1600x900, with a drawn cursor and captions) and writes `scenes.json`. `--only tour,dryrun,extension,live,ops,portal` re-records some scenes.
4. `python scripts/demo/build_video.py --rec <folder> --out demo-video --gif "paper:27:33,dryrun:18:24,engine:1:5,live:26:32"` adds title cards, fast-forwards the waits, and writes `demo-video/marks-entry-automation-demo.mp4` (1920x1080, H.264), `demo-video/CHAPTERS.md` and `docs/media/demo.gif`.

The `demo-video/` folder is not committed; the video is published on YouTube.
