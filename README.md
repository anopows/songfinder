# Songfinder

**Find a recording from a video or audio file.** Check how fast it was playing, or use a title or artist to look for independent releases on Bandcamp.

[Try Songfinder](https://songfinder.andi.sh/?utm_source=github) · [Open the example](https://songfinder.andi.sh/example?utm_source=github) · [How it works](https://songfinder.andi.sh/how-it-works?utm_source=github)

[![Tests](https://github.com/anopows/songfinder/actions/workflows/tests.yml/badge.svg)](https://github.com/anopows/songfinder/actions/workflows/tests.yml)

## Which recording did we dance to?

“Everybody Loves My Baby” has been recorded by many bands. In the [public demonstration](https://songfinder.andi.sh/example?utm_source=github), the clip matches **Nirav Sanghani and the Pacific Six**. Open the [Bandcamp recording](https://pacificsixjazz.bandcamp.com/track/everybody-loves-my-baby), start two seconds in and play it at about **0.93×** to match the clip. The music was slowed by 7.4% with the pitch unchanged.

<p align="center">
  <a href="https://songfinder.andi.sh/?utm_source=github"><img src="docs/images/v0.7.0/upload.png" width="320" alt="Choose a video or audio file in Songfinder"></a>
  <a href="https://songfinder.andi.sh/example?utm_source=github"><img src="docs/images/v0.7.0/example.png" width="320" alt="The public example shows a Bandcamp match at 92.6 percent playback speed"></a>
</p>

## Use the website

1. Choose a [video](https://songfinder.andi.sh/find-song-from-video?utm_source=github), [screen recording](https://songfinder.andi.sh/screen-recording?utm_source=github) or audio file. Aim for 20 seconds of clear music. The site checks the first 10 minutes of files up to 500 MB.
2. Leave the clues blank for a quick lookup. If [Shazam missed the song](https://songfinder.andi.sh/shazam-alternative?utm_source=github), add a title or artist for a deep search. Songfinder can look for candidates on [Bandcamp](https://songfinder.andi.sh/bandcamp?utm_source=github) and the Internet Archive and compare playable audio with your clip.
3. Listen to the suggestion. A quick match is a lead. A deep search can distinguish performances and check for [speed changes](https://songfinder.andi.sh/sped-up-slowed-songs?utm_source=github), including edits that preserve pitch.
4. Give feedback, retry with a clue or share the result. You can save a result card without sharing your media.

The hosted beta needs no account. It deletes the video after extracting audio and keeps the audio privately for up to **90 days** from the original upload. A recognition provider may receive a short excerpt. Result links last 90 days. Anyone with the link can see the result, never your audio. See the [privacy policy](https://songfinder.andi.sh/privacy).

These instructions and screenshots describe the hosted 0.7.0 release. The independent public code snapshot below can differ from the hosted service.

If no recording is confirmed, **Possible song** can suggest a tune from a different
performance. It compares ordered musical phrases with shuffled controls, using
20–120 second clips in the same key and references already found by the search.
This limited fallback does not identify the clip’s performer or establish its
speed and position; the displayed artist belongs to the comparison recording.
A title or performer clue can help it find an appropriate reference.

A match identifies a recorded performance; it does not promise a particular mastering,
pressing, audio quality, or availability in your country. Difficult clips can remain unresolved.

[Privacy, retention and operating limits](docs/hosting.md#data-and-limits).

## Run locally

Use Python **3.12**, [uv](https://docs.astral.sh/uv/getting-started/installation/), and FFmpeg.

```sh
git clone https://github.com/anopows/songfinder.git
cd songfinder
uv venv --python 3.12
uv pip install --python .venv/bin/python -r requirements-web.lock -e . pytest
```

Compare directly with a reference recording:

```sh
.venv/bin/songfinder match my-clip.mp4 reference.mp3
```

Discover a recording online, then verify it:

```sh
.venv/bin/songfinder identify my-clip.mp4 --shazam --audd
.venv/bin/songfinder identify my-clip.mp4 --title "Everybody Loves My Baby"
```

Optional credentials can be placed in `.env`: `SPOTIFY_CLIENT_ID`,
`SPOTIFY_CLIENT_SECRET`, and `AUDD_API_TOKEN`. Do not commit that file.
Recognition adapters and reference providers have their own availability and terms.
The Shazam adapter is unofficial; discovery can fail when services throttle requests.

For the web application and deployment instructions, see [Hosting](docs/hosting.md).
The public entry points are `songfinder.api` and `songfinder.worker`; presentation helpers are separate from the HTTP boundary.

## Development

```sh
.venv/bin/python -m pytest tests -q
node --test tests/frontend.test.cjs
```

Tests generate synthetic audio and use mocked network boundaries. They do not require
private recordings, provider credentials, or live recognition calls. CI runs the same suite.

The core matcher, CLI, public API, separate queue worker, and deployment templates are
included. Private datasets, reference caches, credentials, and historical debug reports
are excluded. The first public commit is a clean snapshot of the deployed implementation.

See the [v0.2.0 release validation and known limits](docs/release-v0.2.0.md),
[How matching works](docs/matching.md) and the [improvement roadmap](docs/roadmap.md).
Report reproducible problems in [GitHub Issues](https://github.com/anopows/songfinder/issues);
please avoid posting private recordings, result URLs, credentials or personal information.

Maintained by [anopows](https://github.com/anopows).

## Public-launch foundations

Version 0.3 adds externally configured Terms, Privacy and Legal Notice pages, result-removal contact links, encrypted off-host database backup jobs and public health probes. Provider daily caps of zero disable recognition calls without waiting. See [hosting](docs/hosting.md) for configuration and release gates. These changes alone do not establish legal approval, calibrated moderation or a completed production rollout.
