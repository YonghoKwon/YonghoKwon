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
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from xml.sax.saxutils import escape

import scene

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "profile"
DATA = OUT / "data.json"
README = ROOT / "README.md"
RULES = ROOT / "scripts" / "stack.json"
FONTS = ROOT / "scripts" / "fonts"
API = "https://api.github.com"
OWNER = os.environ.get("PROFILE_OWNER", "YonghoKwon")

THEMES = {
    "light": {"fg": "#1f2328", "muted": "#59636e", "floor": "#a9b2bd", "idle": "#ccd3da",
              "ramp": ["#2f4fbf", "#0b8792", "#3b9440", "#c26a00"]},
    "dark": {"fg": "#f0f6fc", "muted": "#9198a1", "floor": "#46515e", "idle": "#2f3742",
             "ramp": ["#6a8bff", "#25bfc6", "#79d45a", "#ffb224"]},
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


def dots(points):
    """One path that draws a round dot at every point (needs stroke-linecap: round)."""
    out, px, py = [], None, None
    for x, y in points:
        x, y = round(x, 1), round(y, 1)
        if px is None:
            out.append(f"M{num(x)} {num(y)}h0")
        elif (x, y) != (px, py):
            dy = num(y - py)
            out.append(f"m{num(x - px)}{'' if dy.startswith('-') else ' '}{dy}h0")
        px, py = x, y
    return "".join(out)


def ramp(stops, t):
    t = min(max(t, 0), 1) * (len(stops) - 1)
    i = min(int(t), len(stops) - 2)
    a, b = ([int(c[k:k + 2], 16) for k in (1, 3, 5)] for c in stops[i:i + 2])
    return "#" + "".join(f"{round(p + (q - p) * (t - i)):02x}" for p, q in zip(a, b))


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


# --- hero: name above a scanned factory cell -------------------------------------------

LABELS = [  # (title, detail, world point the leader touches)
    ("디지털 트윈", "Unreal Engine 5, C++", (-1.15, 2.14, 1.32)),
    ("AI와 함께 개발", "Claude, Codex", (1.62, 2.85, 2.86)),
    ("백엔드", "Java, Spring Boot", (5.7, 3.0, 2.15)),
]
HERO = {
    "wide": dict(size=(846, 484), shown=1100, name=(1, 58, 64), bio=(4, 94, 20), text=(16, 14.5), every=1,
                 camera=dict(eye=(-0.9, -5.6, 3.3), target=(1.75, 2.6, 1.35), focal=752, cx=446, cy=316),
                 dot=(1.65, 1.15), labels=[(146, 226), (398, 146), (668, 196)]),
    "narrow": dict(size=(360, 372), shown=480, name=(0, 38, 43), bio=(2, 66, 15.5), text=(13.5, 12.5), every=2,
                   camera=dict(eye=(-0.9, -5.6, 3.3), target=(1.75, 2.6, 1.35), focal=322, cx=190, cy=258),
                   dot=(1.25, 0.9), labels=[(18, 150), (166, 112), (258, 150)]),
}
SECTORS, TOP_Z = 24, 2.95


def hero(cloud, layout, theme):
    L, T = HERO[layout], THEMES[theme]
    (W, H), cam, rng = L["size"], scene.Camera(**L["camera"]), random.Random(3)
    groups = defaultdict(list)  # (sector, colour step) -> screen points
    for p in cloud[::L["every"]]:
        q = cam.project(p[:3])
        if not q or not (2 < q[0] < W - 2 and 0 < q[1] < H - 2):
            continue
        step = -1
        if p.part == "floor":  # thin the floor out towards the edges instead of cropping it
            edge = min(q[0], W - q[0], (H - q[1]) * 1.6) / (W * 0.16)
            if rng.random() > edge:
                continue
        else:
            step = min(9, int(max(p.z, 0) / TOP_Z * 10))
        groups[min(SECTORS - 1, int(p.azimuth * SECTORS)), step].append(q[:2])
    body = [f'<g fill="none" stroke-linecap="round" stroke-width="{L["dot"][0]}">']
    for s in range(SECTORS):
        steps = sorted(k for i, k in groups if i == s)
        if steps:
            body.append(f'<g class="s" style="animation-delay:{s * 75}ms">')
            for k in steps:
                colour = f'stroke="{T["floor"]}" stroke-width="{L["dot"][1]}"' if k < 0 else f'stroke="{ramp(T["ramp"], k / 9)}"'
                body.append(f'<path {colour} d="{dots(groups[s, k])}"/>')
            body.append("</g>")
    body.append("</g>")
    x, y, size = L["name"]
    body.append(f'<text class="n" x="{x}" y="{y}" font-size="{size}" fill="{T["fg"]}">Yongho Kwon</text>')
    x, y, size = L["bio"]
    body.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{T["muted"]}">I want to be a nice developer!!</text>')
    big, small = L["text"]
    for (title, detail, anchor), (x, y) in zip(LABELS, L["labels"]):
        ax, ay, _ = cam.project(anchor)
        lx = max(x + 1, min(ax, x + 60))  # straight up whenever the label allows it
        body.append(f'<path d="M{num(lx)} {num(y + small + 11)}L{num(ax)} {num(ay - 3)}" stroke="{T["muted"]}" fill="none"/>'
                    f'<circle cx="{num(ax)}" cy="{num(ay - 3)}" r="2.4" fill="{T["fg"]}"/>'
                    f'<text x="{x}" y="{y}" font-size="{big}" font-weight="600" fill="{T["fg"]}">{escape(title)}</text>'
                    f'<text x="{x}" y="{num(y + small + 4)}" font-size="{small}" fill="{T["muted"]}">{escape(detail)}</text>')
    css = (font_css((400, 600), name=True) + "@keyframes scan{from{opacity:0}}.s{animation:scan .4s ease-out backwards}"
           "@media(prefers-reduced-motion:reduce){.s{animation:none}}")
    return svg(W, H, L["shown"], "Yongho Kwon. I want to be a nice developer!!", css, "".join(body))


# --- year: contributions as a point cloud ----------------------------------------------

YEAR = {
    "wide": dict(size=(846, 236), shown=1100, week=15.05, skew=(6.4, 8.2), x0=6, base=150, top=138, gap=4.6, dot=3.1, font=14),
    "narrow": dict(size=(360, 204), shown=480, week=6.3, skew=(2.6, 6.6), x0=4, base=134, top=122, gap=3.3, dot=2.3, font=12.5),
}


def year(calendar, layout, theme):
    L, T = YEAR[layout], THEMES[theme]
    W, H = L["size"]
    first = dt.date.fromisoformat(calendar[0][0])
    offset = (first.weekday() + 1) % 7  # weeks start on Sunday, as on GitHub
    cells = [((i + offset) // 7, (i + offset) % 7, dt.date.fromisoformat(d), n) for i, (d, n) in enumerate(calendar)]
    busy = sorted(n for *_, n in cells if n)
    ceiling = busy[int(0.98 * (len(busy) - 1))] if busy else 1  # one record day must not flatten the year
    groups, months = defaultdict(list), []
    for w, d, day, n in cells:
        x, y = L["x0"] + w * L["week"] + d * L["skew"][0], L["base"] + d * L["skew"][1]
        if day.day == 1:
            months.append((L["x0"] + w * L["week"] + 6 * L["skew"][0], f"{day.month}월"))
        if not n:
            groups[-1].append((x, y))
            continue
        levels = max(1, round(math.sqrt(min(n / ceiling, 1)) * L["top"] / L["gap"]))
        for k in range(levels):
            groups[min(9, int(k * L["gap"] / L["top"] * 10))].append((x, y - k * L["gap"]))
    body = [f'<g fill="none" stroke-linecap="round" stroke-width="{L["dot"]}">']
    for k in sorted(groups):
        colour = f'stroke="{T["idle"]}" stroke-width="2"' if k < 0 else f'stroke="{ramp(T["ramp"], k / 9)}"'
        body.append(f'<path {colour} d="{dots(groups[k])}"/>')
    body.append("</g>")
    last = -99
    for x, label in months:
        if last + 38 < x < W - 26:  # skip labels that would touch
            last = x
            body.append(f'<text x="{num(x - 3)}" y="{H - 6}" font-size="{L["font"]}" fill="{T["muted"]}">{label}</text>')
    return svg(W, H, L["shown"], "지난 1년의 GitHub 기여", font_css((400,)), "".join(body))


def year_sentence(calendar):
    total, active = sum(n for _, n in calendar), sum(1 for _, n in calendar if n)
    if not total:
        return "지난 1년 동안 공개된 기여가 없습니다."
    date, most = max(calendar, key=lambda c: c[1])
    day = dt.date.fromisoformat(date)
    return (f"{active}일 동안 모두 {total:,}번 기여했습니다. "
            f"가장 바빴던 날은 {day.month}월 {day.day}일({most:,}번)입니다.")


# --- stack ----------------------------------------------------------------------------


def stack_groups(rules, detected, other):
    hide, found = set(rules["hide"]), set(detected)
    groups = [(g["label"], [i["name"] for i in g["items"] if (i.get("always") or i["name"] in found) and i["name"] not in hide])
              for g in rules["groups"]]
    groups.append((rules["other_label"], [n for n in other if n not in hide]))
    return [g for g in groups if g[1]]


STACK = {
    "wide": dict(width=846, shown=1100, cols=3, title=16, item=19, line=30, gap=38, x=(2, 300, 598)),
    "narrow": dict(width=360, shown=480, cols=2, title=13.5, item=15.5, line=25, gap=28, x=(1, 184)),
}


def stack(groups, layout, theme):
    L, T = STACK[layout], THEMES[theme]
    body, y = [], L["title"] + 2
    for r in range(0, len(groups), L["cols"]):
        row = groups[r:r + L["cols"]]
        for (label, items), x in zip(row, L["x"]):
            body.append(f'<text x="{x}" y="{num(y)}" font-size="{L["title"]}" fill="{T["muted"]}">{escape(label)}</text>')
            for k, name in enumerate(items):
                body.append(f'<text x="{x}" y="{num(y + (k + 1) * L["line"])}" font-size="{L["item"]}" font-weight="600" fill="{T["fg"]}">{escape(name)}</text>')
        y += (max(len(i) for _, i in row) + 1) * L["line"] + L["gap"]
    height = math.ceil(y - L["gap"] - L["line"] + 8)
    return svg(L["width"], height, L["shown"], "쓰는 기술", font_css((400, 600)), "".join(body))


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
    cloud, files = scene.scan(), {}
    for layout in ("wide", "narrow"):
        for theme in THEMES:
            files[f"hero-{layout}-{theme}.svg"] = hero(cloud, layout, theme)
            files[f"year-{layout}-{theme}.svg"] = year(data["calendar"], layout, theme)
            files[f"stack-{layout}-{theme}.svg"] = stack(groups, layout, theme)
    readme = README.read_text()
    sentence = year_sentence(data["calendar"])
    readme = fill(readme, "hero", picture("hero", "Yongho Kwon. I want to be a nice developer!! 컨베이어, 로봇 팔, 제어반이 있는 공장을 가상 LiDAR로 스캔한 점구름"))
    readme = fill(readme, "year", sentence + "\n\n" + picture("year", "지난 1년의 날짜별 기여를 점의 높이로 나타낸 그림"))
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
