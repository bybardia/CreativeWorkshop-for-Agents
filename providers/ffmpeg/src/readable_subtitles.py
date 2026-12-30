"""Give captions enough time to read, and lines that fit, without changing a word."""
import html
import re
import unicodedata

MOST_SHIFT = 0.5        # seconds a caption may appear before or after its words are said
TOUCHING = 0.3          # seconds; captions closer than this follow each other without a pause
ROUNDING = 0.002        # seconds; file times are whole milliseconds
TAG = re.compile(r"</?[biu]>")
SPEAKER = re.compile(r"(?:<[biu]>)*[-\u2010-\u2015]\s*\S")
SENTENCE_END, PAUSE = ".!?\u2026\u3002\uff01\uff1f", ",;:\u2013\u2014\u3001\uff0c"


def width(text):
    """Characters as a reader counts them: no marks, and a Chinese, Japanese or Korean character as two."""
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in html.unescape(TAG.sub("", text)))


def _pieces(text):
    """The parts between which a line may break. Each keeps the space before it."""
    text = re.sub(r"\s+(</[biu]>)", r"\1 ", re.sub(r"(<[biu]>)\s+", r" \1", text))
    pieces = []
    for word in text.split():
        parts = [word]
        if any(unicodedata.east_asian_width(c) in "WF" for c in word):      # no spaces: break between characters
            parts = re.findall(r"(?:<[biu]>)*(?:&\w+;|[!-;=-~]+|[^<])(?:</[biu]>|[\u3001\u3002\uff01\uff0c\uff1f\u300d\u300f\u30fc])*", word)
            if "".join(parts) != word:
                parts = [word]
        pieces += [" " + parts[0], *parts[1:]]
    return pieces


def _line_count(pieces, longest):
    count, used = 1, 0
    for piece in pieces:
        size = width(piece if used else piece.lstrip())
        if used and used + size > longest:
            count, used = count + 1, width(piece.lstrip())
        else:
            used += size
    return count


def _divide(pieces, fits):
    """The fewest groups that fit, of about equal length, and ending where a sentence or a clause ends if possible."""
    size, ends = [width(p) for p in pieces], [TAG.sub("", p)[-1:] for p in pieces]
    best = {0: (0, 0.0, None)}
    whole = sum(size)
    fewest = {0: 0}
    for end in range(1, len(pieces) + 1):                # first how many groups it takes
        for start in range(end - 1, -1, -1):
            if end - start > 1 and not fits(pieces[start:end]):
                break
            fewest[end] = min(fewest.get(end, len(pieces)), fewest[start] + 1)
    target = max(whole / fewest[len(pieces)], 1)
    for end in range(1, len(pieces) + 1):
        for start in range(end - 1, -1, -1):
            if end - start > 1 and not fits(pieces[start:end]):
                break
            count, cost, _ = best[start]
            cost += ((sum(size[start:end]) - target) / target) ** 2
            if end < len(pieces):
                cost -= 0.4 if ends[end - 1] in SENTENCE_END else 0.2 if ends[end - 1] in PAUSE else 0
            if end not in best or (count + 1, cost) < best[end][:2]:
                best[end] = (count + 1, cost, start)
    groups, end = [], len(pieces)
    while end:
        start = best[end][2]
        groups.insert(0, pieces[start:end])
        end = start
    return groups


def _lines(pieces, longest):
    groups = _divide(pieces, lambda group: _line_count(group, longest) == 1)
    return ["".join(group).strip() for group in groups]


def _close_marks(texts):
    """Italics that run on from one caption into the next are closed in the first and opened in the second."""
    opened, closed = [], []
    for text in texts:
        text = "".join(opened) + text
        opened = []
        for tag in TAG.findall(text):
            if tag[1] != "/":
                opened.append(tag)
            elif f"<{tag[2:]}" in opened:
                opened.remove(f"<{tag[2:]}")
        closed.append(text + "".join(f"</{tag[1:]}" for tag in reversed(opened)))
    return closed


def split(cue, longest, most_lines):
    """One caption as one or more that fit. Lines that already fit stay as their author broke them."""
    start, end, text = cue
    lines = text.split("\n")
    if len(lines) <= most_lines and all(width(line) <= longest for line in lines):
        return [cue]
    turns = [text]
    if sum(bool(SPEAKER.match(line)) for line in lines) > 1:             # a line for each speaker: never run them together
        turns = []
        for line in lines:
            if SPEAKER.match(line) or not turns:
                turns.append(line)
            else:
                turns[-1] += "\n" + line
    parts = []
    for turn in turns:
        for group in _divide(_pieces(turn), lambda group: _line_count(group, longest) <= most_lines):
            parts.append("\n".join(_lines(group, longest)))
    parts = _close_marks(parts)
    whole, at, cues = sum(map(width, parts)) or 1, 0, []
    for part in parts:
        since, at = at, at + width(part)
        cues.append((start + (end - start) * since / whole, start + (end - start) * at / whole, part))
    return cues


def _needed(text, speed, shortest):
    return max(shortest, width(text.replace("\n", " ")) / speed)


def _retime(cues, said, speed, shortest):
    """Lengthen what is too fast: first into silence, then with time a neighbour can spare."""
    times = [[start, max(start, end)] for start, end, _ in cues]
    need = [_needed(text, speed, shortest) for _, _, text in cues]
    before = float("-inf")                                  # when the last of the earlier captions leaves
    for i, now in enumerate(times):
        after = times[i + 1] if i + 1 < len(times) else None

        def missing():
            return max(0, need[i] - (now[1] - now[0]))
        silence = after[0] - now[1] if after else float("inf")
        now[1] += min(missing(), max(0, silence))
        earlier = MOST_SHIFT - (said[i][0] - now[0])
        now[0] -= max(0, min(missing(), now[0] - max(before, 0), earlier))
        if after and abs(after[0] - now[1]) < ROUNDING:
            behind = max(0, times[i + 2][0] - after[1]) if i + 2 < len(times) else float("inf")      # it can stay longer in turn
            spare = min(after[1] - after[0] + behind - need[i + 1], MOST_SHIFT - (after[0] - said[i + 1][0]))
            step = max(0, min(missing(), spare))
            now[1] += step
            after[0] += step
        if i and abs(times[i - 1][1] - now[0]) < ROUNDING and before == times[i - 1][1]:
            spare = min(before - times[i - 1][0] - need[i - 1], MOST_SHIFT - (said[i][0] - now[0]))
            step = max(0, min(missing(), spare))
            now[0] -= step
            times[i - 1][1] -= step
        before = max(before, now[1])
    return [(*time, text) for time, (_, _, text) in zip(times, cues)]


def _join(cues, said, longest, most_lines, shortest):
    """Put a caption that only flashes up together with one said right before or after it, if both fit on the screen."""
    joined, spoken = [], []
    for cue, words in zip(cues, said):
        if joined:
            last = joined[-1]
            flash = min(last[1] - last[0], cue[1] - cue[0]) < shortest - ROUNDING
            if flash and 0 <= words[0] - spoken[-1][1] + ROUNDING < TOUCHING and not (SPEAKER.match(last[2]) or SPEAKER.match(cue[2])):
                pieces = _pieces(f"{last[2]} {cue[2]}")
                if _line_count(pieces, longest) <= most_lines:
                    joined[-1] = (last[0], cue[1], "\n".join(_lines(pieces, longest)))
                    spoken[-1] = (spoken[-1][0], words[1])
                    continue
        joined.append(cue)
        spoken.append(words)
    return joined, spoken


def too_fast(cues, speed, shortest):
    return [cue for cue in cues if cue[1] - cue[0] < _needed(cue[2], speed, shortest) - ROUNDING]


def tidy(cues, speed=17, longest=42, most_lines=2, shortest=1.0):
    """Captions as (start, end, text with line breaks), in the order they appear."""
    fitting = [part for cue in sorted(cues, key=lambda cue: cue[0]) for part in split(cue, longest, most_lines)]
    said = [cue[:2] for cue in fitting]
    timed = _retime(fitting, said, speed, shortest)
    return _retime(*_join(timed, said, longest, most_lines, shortest), speed, shortest)
