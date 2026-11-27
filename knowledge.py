"""Finds the parts of docs/ that match a ticket. Plain keyword matching: no
embeddings or vector database, which is plenty for a few dozen pages. Put your
help center articles in docs/ as Markdown (one file per article)."""

import math
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
STOP = set("a an and are as at be but by can do for from have how i if in is it me my of on or our please so that the this to was we what when why with you your use help support thanks thank hello hi".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP and len(w) > 2}


def _sections():
    folder = os.path.join(HERE, "docs")
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".md"):
            continue
        text = open(os.path.join(folder, name)).read()
        title = (re.search(r"^# (.+)$", text, re.M) or [None, name])[1]
        for part in re.split(r"\n(?=## )", text):
            heading = (re.search(r"^## (.+)$", part, re.M) or [None, ""])[1]
            yield {"title": f"{title}: {heading}" if heading else title, "text": part.strip()}


def search(query: str, k: int = 3) -> list[dict]:
    """Scores each section by the query words it shares, rarer words counting more."""
    sections = [(s, _words(s["title"] + " " + s["text"])) for s in _sections()]
    if not sections:
        return []
    df: dict[str, int] = {}
    for _, words in sections:
        for w in words:
            df[w] = df.get(w, 0) + 1
    q = _words(query)
    scored = sorted(((sum(math.log(len(sections) / df[w]) for w in q & words), s) for s, words in sections), key=lambda x: -x[0])
    best = scored[0][0]
    if best < 2.5:
        return []
    # Keep sections that match about as well as the best one, so one shared word doesn't pull in an unrelated page.
    return [s for score, s in scored[:k] if score >= best / 2]
