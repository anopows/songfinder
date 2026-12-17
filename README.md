<h1 align="center">Songfinder</h1>

<p align="center">
  <strong>Find the song in your video.</strong><br>
  Identify the exact recording, even if it’s been sped up or slowed down.
</p>

<p align="center">
  <a href="https://songfinder.andi.sh/?utm_source=github"><strong>Try Songfinder →</strong></a> ·
  <a href="https://songfinder.andi.sh/how-it-works?utm_source=github">How it works</a>
</p>

<p align="center">
  <a href="https://songfinder.andi.sh/?utm_source=github"><img src="docs/images/v0.8.2/upload.png" width="320" alt="Choose a video or audio clip in Songfinder"></a>
  <img src="docs/images/v0.8.2/illustration.png" width="320" alt="Illustrative result for a fictional recording, starting at 1:24 and playing at 110% speed">
  <br>
  <em>Sample result with a fictional track.</em>
</p>

## Right song, wrong version?

Did someone speed up the chorus, or is it a different performance? Add a title or artist to run a **deep search**. Songfinder compares your clip with available recordings, including tracks from [Bandcamp](https://songfinder.andi.sh/bandcamp?utm_source=github) and the Internet Archive.

In the example above, the clip plays 10% faster. Skip to **1:24** in the original and set the playback speed to **1.10×** to follow along.

## Find a song

Songfinder is free and requires no account. [Choose a video, screen recording or audio file](https://songfinder.andi.sh/?utm_source=github). Aim for 20 seconds of clear music. The website checks the first 10 minutes of files up to 500 MB.

- **No clues?** Leave the title and artist blank and choose **Find the song** for a quick suggestion.
- **Know the title or artist?** Enter either one and choose **Run deep search**. If a quick suggestion sounds close, try its title here.

Listen for a detail like a drum fill or the singer’s first line. You can retry with another clue, give feedback or save a result card.

[Music in a video](https://songfinder.andi.sh/find-song-from-video?utm_source=github) · [Screen recordings](https://songfinder.andi.sh/screen-recording?utm_source=github) · [When Shazam misses](https://songfinder.andi.sh/shazam-alternative?utm_source=github) · [Sped-up or slowed songs](https://songfinder.andi.sh/sped-up-slowed-songs?utm_source=github)

## Reading a result

- **Quick match** suggests a song. The recording and playback speed still need checking.
- **Possible song** means the tune may be the same. The artist shown performed the comparison recording. The performer, speed and start time in your clip remain unverified.
- **Exact match** identifies the performance. Several releases can share it. Deep search can estimate playback speed even when the pitch stays the same.

## Privacy and sharing

The hosted service deletes your video after extracting the audio. It keeps the audio privately for up to **90 days** from the original upload. A recognition provider may receive a short excerpt.

Result links last **90 days**. Anyone with the link can see the result. Your audio stays private. See the [privacy policy](https://songfinder.andi.sh/privacy).

## Run locally

This repository is an independent snapshot. Its interface and [operating limits](docs/hosting.md#data-and-limits) can differ from the hosted service.

Use Python **3.12**, [uv](https://docs.astral.sh/uv/getting-started/installation/), and FFmpeg.

```sh
git clone https://github.com/anopows/songfinder.git
cd songfinder
uv venv --python 3.12
uv pip install --python .venv/bin/python -r requirements-web.lock -e . pytest
```

If you have a reference recording, compare the two files directly.

```sh
.venv/bin/songfinder match my-clip.mp4 reference.mp3
```

To search online, try recognition or supply a song title.

```sh
.venv/bin/songfinder identify my-clip.mp4 --shazam --audd
.venv/bin/songfinder identify my-clip.mp4 --title "Song Title"
```

You can store `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` and `AUDD_API_TOKEN`
in an optional `.env` file. Do not commit that file.
Recognition adapters and reference providers have their own availability and terms.
The Shazam adapter is unofficial. Services may throttle requests, which can prevent discovery.

For the web application and deployment instructions, see [Hosting](docs/hosting.md).
The web API and queue worker start from `songfinder.api` and `songfinder.worker`.

## Development

[![Tests](https://github.com/anopows/songfinder/actions/workflows/tests.yml/badge.svg)](https://github.com/anopows/songfinder/actions/workflows/tests.yml)

```sh
.venv/bin/python -m pytest tests -q
node --test tests/frontend.test.cjs
```

Tests generate synthetic audio and use mocked network boundaries. They do not require
private recordings, provider credentials, or live recognition calls. CI runs the same suite.

See the [initial release validation and known limits](docs/release-v0.2.0.md),
[How matching works](docs/matching.md) and the [improvement roadmap](docs/roadmap.md).
Report reproducible problems in [GitHub Issues](https://github.com/anopows/songfinder/issues).
Please avoid posting private recordings, result URLs, credentials or personal information.

Maintained by [anopows](https://github.com/anopows).
