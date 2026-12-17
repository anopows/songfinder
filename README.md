# Songfinder

**Find the song in your video.**

Upload a video, screen recording or audio clip for free. Songfinder can identify the exact recording, even if someone sped it up or slowed it down. No account needed.

[Try Songfinder](https://songfinder.andi.sh/?utm_source=github) · [How it works](https://songfinder.andi.sh/how-it-works?utm_source=github)

## Right song, wrong version?

You recognize the chorus in a screen recording, but the album track sounds slower. Did someone speed it up for the video, or are you hearing a different performance?

Give Songfinder a title or artist. A **deep search** compares the audio in your clip with available recordings, including tracks from [Bandcamp](https://songfinder.andi.sh/bandcamp?utm_source=github) and the Internet Archive.

Suppose the studio recording matches. Here’s how to play along with the video.

| Example result | What to do |
| --- | --- |
| Start in original · **1:24** | Skip to 1 minute 24 seconds in the studio recording. |
| Clip speed · **110.0%** | Set playback to **1.10×** to match the faster chorus. |

## Find a song

[Choose a file](https://songfinder.andi.sh/?utm_source=github). Aim for 20 seconds of clear music. The website checks the first 10 minutes of files up to 500 MB.

- **No clues?** Leave the title and artist blank and choose **Find the song** for a quick suggestion.
- **Know the title or artist?** Enter either one and choose **Run deep search**. If a quick suggestion sounds close, try its title here.

Listen for a detail like a drum fill or the singer’s first line. You can retry with another clue, give feedback or save a result card.

[Music in a video](https://songfinder.andi.sh/find-song-from-video?utm_source=github) · [Screen recordings](https://songfinder.andi.sh/screen-recording?utm_source=github) · [When Shazam misses](https://songfinder.andi.sh/shazam-alternative?utm_source=github) · [Sped-up or slowed songs](https://songfinder.andi.sh/sped-up-slowed-songs?utm_source=github)

<p align="center">
  <a href="https://songfinder.andi.sh/?utm_source=github"><img src="docs/images/v0.7.0/upload.png" width="300" alt="Choose a file on the Songfinder upload screen in an earlier beta"></a>
</p>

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
