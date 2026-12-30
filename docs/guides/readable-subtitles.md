# Fix subtitles that go by too fast

Captions from speech recognition or a translation are often too long for the screen,
or gone before anyone has read them:

```sh
bin/cw run video.subtitle.make-readable talk.srt -o readable.srt
```

On Windows, use `bin\cw.cmd` instead of `bin/cw`.

No word is changed or lost. In this order, the tool:

1. splits a caption that is too long, where a sentence or a clause ends if it can;
2. lets a caption stay longer when nobody speaks after it, or appear up to half a second early;
3. takes up to half a second from a neighbour that has time to spare;
4. joins a caption that only flashes up with the one said right before or after it.

Lines that already fit keep their breaks, and two speakers in one caption stay on their own lines.

| Setting | Default | What it changes |
| --- | --- | --- |
| `reading_speed` | 17 | Most characters per second. 13 suits children. |
| `line_length` | 42 | Most characters in a line. Use about 25 for upright video. |
| `max_lines` | 2 | Most lines in a caption. |
| `shortest` | 1 | Seconds that even a single word stays. |
| `format` | `srt` | `vtt` for websites, `ass` for players that style text. |

A Chinese, Japanese or Korean character counts as two.

Somebody who talks very fast leaves no time to give. The result then says how many
captions are still too fast (`too_fast`) and when the first 20 of them start
(`too_fast_at`), so you can shorten their words yourself.

SRT, WebVTT and ASS files go in. Bold, italics and underlining stay; colours and fonts do not.
If the captions run early or late as a whole, use `video.subtitle.sync` first.
