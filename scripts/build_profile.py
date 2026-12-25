#!/usr/bin/env python3
"""Build the profile README images.

    python3 scripts/build_profile.py           # fetch from GitHub, then render
    python3 scripts/build_profile.py render    # render again from profile/data.json

`fetch` needs GITHUB_TOKEN. It stores only daily contribution counts and the names of
detected technologies: no repository names, so nothing leaks when a repo turns private.
If GitHub cannot be reached the script exits with an error and leaves every file alone.
Standard library only.
"""
import base64
import datetime as dt
import fnmatch
import json
import math
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from xml.sax.saxutils import escape

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "profile"
DATA = OUT / "data.json"
README = ROOT / "README.md"
RULES = ROOT / "scripts" / "stack.json"
FONTS = ROOT / "scripts" / "fonts"
API = "https://api.github.com"
OWNER = os.environ.get("PROFILE_OWNER", "YonghoKwon")

THEMES = {
    "light": {"fg": "#1f2328", "muted": "#59636e", "idle": "#d1d9e0", "bar": "#2b7f88"},
    "dark": {"fg": "#f0f6fc", "muted": "#9198a1", "idle": "#3d444d", "bar": "#4fa9b1"},
}


# --- fetch ----------------------------------------------------------------------------


def request(path, body=None, attempts=4):
    """GET a REST path, or POST a GraphQL body. Retries transient failures."""
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body else None)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "profile-readme")
    if os.environ.get("GITHUB_TOKEN"):
        req.add_header("Authorization", "Bearer " + os.environ["GITHUB_TOKEN"])
    for n in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError) as e:
            code = getattr(e, "code", None)
            if n == attempts - 1 or (code and code < 500 and code != 429):
                raise
            time.sleep(2 ** (n + 1))


def fetch_calendar(owner):
    query = """query($login: String!) { user(login: $login) { contributionsCollection {
      contributionCalendar { weeks { contributionDays { date contributionCount } } } } } }"""
    res = request("/graphql", {"query": query, "variables": {"login": owner}})
    if res.get("errors") or not (res.get("data") or {}).get("user"):
        raise RuntimeError(f"contribution calendar unavailable: {res.get('errors')}")
    weeks = res["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
    return [[d["date"], d["contributionCount"]] for w in weeks for d in w["contributionDays"]]


def fetch_repos(owner, rules):
    """Public, original repositories as {languages, topics, paths, read(path)}."""
    listed, page = [], 1
    while True:
        batch = request(f"/users/{owner}/repos?type=owner&per_page=100&page={page}")
        listed += batch
        if len(batch) < 100:
            break
        page += 1
    skip = {n.lower() for n in rules["skip_repos"]} | {owner.lower()}
    repos = []
    for r in listed:
        if r["private"] or r["fork"] or r["archived"] or r["name"].lower() in skip:
            continue
        full, languages = r["full_name"], request(f"/repos/{r['full_name']}/languages")
        if not languages:  # empty repository
            continue
        tree = request(f"/repos/{full}/git/trees/{urllib.parse.quote(r['default_branch'])}?recursive=1")

        def read(path, full=full):
            got = request(f"/repos/{full}/contents/{urllib.parse.quote(path)}")
            return base64.b64decode(got.get("content") or "").decode("utf-8", "replace")

        repos.append({"languages": languages, "topics": r.get("topics") or [], "read": read,
                      "paths": [t["path"] for t in tree["tree"] if t["type"] == "blob"]})
    return repos


def language_shares(repos):
    """Average each repository's own mix, so one huge repository cannot drown the rest."""
    shares = defaultdict(float)
    for r in repos:
        total = sum(r["languages"].values())
        for name, size in r["languages"].items():
            shares[name] += size / total / len(repos)
    return dict(shares)


def detect(repos, rules, max_reads=6):
    """Names of non-pinned technologies found in the repositories."""
    shares = language_shares(repos)
    topics = {t for r in repos for t in r["topics"]}
    cache = {}

    def contains(glob, text):
        for i, r in enumerate(repos):
            for p in sorted(fnmatch.filter(r["paths"], glob), key=lambda p: (p.count("/"), p))[:max_reads]:
                if (i, p) not in cache:
                    cache[i, p] = r["read"](p).lower()
                if text.lower() in cache[i, p]:
                    return True
        return False

    def found(item):
        return (any(shares.get(n, 0) >= rules["min_language_share"] for n in item.get("languages", []))
                or bool(topics & set(item.get("topics", [])))
                or any(fnmatch.filter(r["paths"], g) for g in item.get("files", []) for r in repos)
                or any(contains(c["glob"], c["text"]) for c in item.get("file_contains", [])))

    items = [i for g in rules["groups"] for i in g["items"]]
    names = [i["name"] for i in items if not i.get("always") and found(i)]
    known = {i["name"] for i in items} | {n for i in items for n in i.get("languages", [])}
    other = [n for n, s in sorted(shares.items(), key=lambda kv: -kv[1])
             if s >= rules["other_min_share"] and n not in known and n not in rules["ignore_languages"]]
    return names, other


def fetch(owner=OWNER):
    rules = json.loads(RULES.read_text())
    calendar = fetch_calendar(owner)
    detected, other = detect(fetch_repos(owner, rules), rules)
    return {"calendar": calendar, "detected": detected, "other": other}


# --- drawing helpers ------------------------------------------------------------------


def num(v):
    s = f"{v:.1f}".rstrip("0").rstrip(".")
    s = "0" if s in ("-0", "") else s
    return s.replace("0.", ".", 1) if s.startswith(("0.", "-0.")) else s


def font_css(weights, name=False):
    def face(family, file, weight, rng=""):
        data = base64.b64encode((FONTS / file).read_bytes()).decode()
        rng = f";unicode-range:{rng}" if rng else ""
        return (f"@font-face{{font-family:{family};font-weight:{weight};"
                f"src:url(data:font/woff2;base64,{data}) format('woff2'){rng}}}")

    css = [face("N", "archivo-name.woff2", 700)] if name else []
    for w in weights:
        css += [face("P", f"plex-latin-{w}.woff2", w, "U+0-7F"), face("P", f"plex-korean-{w}.woff2", w, "U+AC00-D7A3")]
    fallback = '-apple-system,BlinkMacSystemFont,"Segoe UI","Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif'
    return "".join(css) + f"text{{font-family:P,{fallback}}}.n{{font-family:N,{fallback};font-weight:700}}"


def svg(w, h, shown, title, css, body):
    """`shown` is the intrinsic width: the README lets it shrink to fit but never grow."""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{shown}" height="{round(h * shown / w)}" '
            f'viewBox="0 0 {w} {h}" role="img"><title>{escape(title)}</title><style>{css}</style>{body}</svg>\n')


# --- name -----------------------------------------------------------------------------

HERO = {
    "wide": dict(size=(846, 128), shown=1100, name=(1, 64, 72), bio=(4, 108, 22)),
    "narrow": dict(size=(360, 80), shown=560, name=(0, 38, 43), bio=(2, 68, 15.5)),
}


def hero(layout, theme):
    L, T = HERO[layout], THEMES[theme]
    x, y, size = L["name"]
    body = f'<text class="n" x="{x}" y="{y}" font-size="{size}" fill="{T["fg"]}">Yongho Kwon</text>'
    x, y, size = L["bio"]
    body += f'<text x="{x}" y="{y}" font-size="{size}" fill="{T["muted"]}">I want to be a nice developer!!</text>'
    return svg(*L["size"], L["shown"], "Yongho Kwon. I want to be a nice developer!!", font_css((400,), name=True), body)


# --- stack: one row per group ----------------------------------------------------------


def stack_groups(rules, detected, other):
    hide, found = set(rules["hide"]), set(detected)
    groups = [(g["label"], [i["name"] for i in g["items"] if (i.get("always") or i["name"] in found) and i["name"] not in hide])
              for g in rules["groups"]]
    groups.append((rules["other_label"], [n for n in other if n not in hide]))
    return [g for g in groups if g[1]]


STACK = {
    "wide": dict(width=846, shown=1100, x=148, size=17, line=26, gap=12),
    "narrow": dict(width=360, shown=560, x=92, size=14, line=21, gap=10),
}


def wrap(items, limit):
    """Join items with commas, breaking only between items. `limit` is in characters."""
    lines = [""]
    for i, name in enumerate(items):
        part = name + ("," if i < len(items) - 1 else "")
        if lines[-1] and len(lines[-1]) + 1 + len(part) > limit:
            lines.append(part)
        else:
            lines[-1] = f"{lines[-1]} {part}".strip()
    return lines


def stack(groups, layout, theme):
    L, T = STACK[layout], THEMES[theme]
    limit = int((L["width"] - L["x"]) / (L["size"] * 0.56))  # 0.56em: a cautious average glyph width
    body, y = [], L["size"]
    for label, items in groups:
        body.append(f'<text x="0" y="{num(y)}" font-size="{L["size"]}" fill="{T["muted"]}">{escape(label)}</text>')
        for line in wrap(items, limit):
            body.append(f'<text x="{L["x"]}" y="{num(y)}" font-size="{L["size"]}" fill="{T["fg"]}">{escape(line)}</text>')
            y += L["line"]
        y += L["gap"]
    height = math.ceil(y - L["gap"] - L["line"] + 8)
    return svg(L["width"], height, L["shown"], "쓰는 기술", font_css((400,)), "".join(body))


# --- year: contributions per week ------------------------------------------------------

YEAR = {
    "wide": dict(size=(846, 112), shown=1100, base=82, top=76, bar=8, font=14),
    "narrow": dict(size=(360, 84), shown=560, base=60, top=55, bar=3.6, font=12.5),
}


def weekly(calendar):
    """[(first day, contributions)] per week, weeks starting on Sunday as on GitHub."""
    weeks = []
    for d, n in calendar:
        day = dt.date.fromisoformat(d)
        if not weeks or day.weekday() == 6:
            weeks.append([day, 0])
        weeks[-1][1] += n
    return weeks


def year(calendar, layout, theme):
    L, T = YEAR[layout], THEMES[theme]
    (W, H), weeks = L["size"], weekly(calendar)
    step = (W - L["bar"]) / max(1, len(weeks) - 1)
    most = max(n for _, n in weeks) or 1
    body, last, month = [], -99, weeks[0][0].month
    for i, (day, n) in enumerate(weeks):
        x, h = i * step, max(2, n / most * L["top"])
        body.append(f'<rect x="{num(x)}" y="{num(L["base"] - h)}" width="{L["bar"]}" height="{num(h)}" fill="{T["bar" if n else "idle"]}"/>')
        if day.month != month:
            month = day.month
            if last + 40 < x < W - 26:  # skip labels that would touch
                body.append(f'<text x="{num(x)}" y="{H - 8}" font-size="{L["font"]}" fill="{T["muted"]}">{month}월</text>')
                last = x
    return svg(W, H, L["shown"], "지난 1년의 주별 GitHub 기여", font_css((400,)), "".join(body))


def year_sentence(calendar):
    total, active = sum(n for _, n in calendar), sum(1 for _, n in calendar if n)
    return f"{active}일 동안 {total:,}번 기여했습니다." if total else "공개된 기여가 없습니다."


# --- output ---------------------------------------------------------------------------


def picture(name, alt):
    """Phones and narrow columns get their own drawing, so text stays readable."""
    narrow = "(max-width: 1011px)"
    return "\n".join([
        "<picture>",
        f'  <source media="{narrow} and (prefers-color-scheme: dark)" srcset="./profile/{name}-narrow-dark.svg">',
        f'  <source media="{narrow}" srcset="./profile/{name}-narrow-light.svg">',
        f'  <source media="(prefers-color-scheme: dark)" srcset="./profile/{name}-wide-dark.svg">',
        f'  <img alt="{escape(alt, {chr(34): "&quot;"})}" src="./profile/{name}-wide-light.svg">',
        "</picture>"])


def fill(text, key, content):
    """Replace what sits between <!-- key --> and <!-- /key -->."""
    new, n = re.subn(rf"(<!-- {key} -->\n).*?(\n<!-- /{key} -->)", lambda m: m[1] + content + m[2], text, flags=re.S)
    if n != 1:
        raise RuntimeError(f"README.md must contain exactly one <!-- {key} --> block")
    return new


def render(data):
    groups = stack_groups(json.loads(RULES.read_text()), data["detected"], data["other"])
    files = {}
    for layout in ("wide", "narrow"):
        for theme in THEMES:
            files[f"hero-{layout}-{theme}.svg"] = hero(layout, theme)
            files[f"year-{layout}-{theme}.svg"] = year(data["calendar"], layout, theme)
            files[f"stack-{layout}-{theme}.svg"] = stack(groups, layout, theme)
    readme = README.read_text()
    sentence = year_sentence(data["calendar"])
    readme = fill(readme, "hero", picture("hero", "Yongho Kwon. I want to be a nice developer!!"))
    readme = fill(readme, "year", sentence + "\n\n" + picture("year", "지난 1년의 주별 기여를 나타낸 막대그래프"))
    readme = fill(readme, "stack", picture("stack", ". ".join(f"{label}: {', '.join(items)}" for label, items in groups)))
    OUT.mkdir(exist_ok=True)  # everything is built before the first write
    for name, content in files.items():
        (OUT / name).write_text(content)
    README.write_text(readme)
    print(sentence)
    for label, items in groups:
        print(f"{label}: {', '.join(items)}")


def main(argv):
    mode = argv[0] if argv else "all"
    if mode not in ("all", "render"):
        sys.exit(__doc__)
    if mode == "all":
        data = fetch()
        OUT.mkdir(exist_ok=True)
        DATA.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    render(json.loads(DATA.read_text()))


if __name__ == "__main__":
    main(sys.argv[1:])
