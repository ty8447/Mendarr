"""What happens to a reported issue when it comes in: repair it, ask first, reject it, or only list it.

Rules are tried from top to bottom and the first one that fits decides, like the rules of a mailbox. Every condition of a
rule has to fit. Something that isn't known, such as the folder of a title that isn't in the library, fits no condition,
so a rule never acts on a guess. Without a fitting rule the general setting decides."""
import math, re

from . import config, db

ACTIONS = ("ask", "repair", "reject", "list")
EPISODE = re.compile(r"\bS(\d{1,3})\s*E(\d{1,3})\b", re.I)
CHOICE, TEXT, NUMBER = ("is", "not"), ("has", "lacks"), ("over", "under")
FIELDS = {"scope": CHOICE, "type": CHOICE, "kind": CHOICE, "folder": CHOICE, "title": TEXT, "who": TEXT, "text": TEXT, "files": NUMBER, "size": NUMBER}
OPTIONS = {"scope": ("movie", "episode", "season", "show"), "type": config.ISSUE_TYPES, "kind": ("movie", "show")}


def _text(x, limit, what):
    if not isinstance(x, str) or len(x.strip()) > limit:
        raise ValueError(f"{what} can have up to {limit} characters.")
    return x.strip()


def clean(rules):
    """Return the rules with nothing unexpected in them, or raise ValueError with a message for the settings page."""
    if not isinstance(rules, list) or len(rules) > 100 or not all(isinstance(r, dict) for r in rules):
        raise ValueError("Must be a list of up to 100 rules.")
    out = []
    for n, r in enumerate(rules, 1):
        name = _text(r.get("name") or "", 60, "The name of a rule") or f"Rule {n}"
        given = r.get("conditions") or []
        if r.get("action") not in ACTIONS or not isinstance(given, list) or len(given) > 20 or not all(isinstance(c, dict) for c in given):
            raise ValueError(f'The rule "{name}" is not complete.')
        out.append(dict(name=name, on=r.get("on", True) is True, action=r["action"], conditions=[_condition(c, name) for c in given],
                        reason=_text(r.get("reason") or "", 1000, "The reason") if r["action"] == "reject" else ""))
    return out


def _condition(c, name):
    field, op, value = c.get("field"), c.get("op"), c.get("value")
    if not isinstance(field, str) or op not in FIELDS.get(field, ()):
        raise ValueError(f'The rule "{name}" has a condition that is not complete.')
    if op in CHOICE:
        options = config.roots() if field == "folder" else OPTIONS[field]
        if not isinstance(value, list) or not value:
            raise ValueError(f'Choose something for every condition of the rule "{name}".')
        if gone := [v for v in value if v not in options]:
            raise ValueError(f'{str(gone[0])[:200]} in the rule "{name}" is not a root folder any more.' if field == "folder" else "Choose from the list.")
        value = [o for o in options if o in value]
    elif op in TEXT:
        value = _text(value, 200, "A text to look for")
        if not value:
            raise ValueError(f'Enter a text for every condition of the rule "{name}".')
    elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1_000_000:
        raise ValueError(f'Enter a number for every condition of the rule "{name}".')
    return dict(field=field, op=op, value=value)


def facts(row):
    """What is known about an issue; None for what isn't."""
    said = {(int(a), int(b)) for a, b in EPISODE.findall(row["text"] or "")} if not row["season"] else set()
    if row["season"] and row["episode"]:
        said = {(row["season"], row["episode"])}
    scope = "movie" if row["kind"] == "movie" else "episode" if said else "season" if row["season"] else "show"
    title = db.one("SELECT name, path FROM titles WHERE id=?", row["title_id"]) if row["title_id"] else None
    files = db.rows("SELECT path, size, season, episode FROM media WHERE title_id=?", row["title_id"]) if title else []
    if scope == "episode":
        files = [f for f in files if (f["season"], f["episode"]) in said]
    elif scope == "season":
        files = [f for f in files if f["season"] == row["season"]]
    paths = [f["path"] for f in files] or ([title["path"]] if title else [])
    return dict(scope=scope, type=row["type"], kind=row["kind"], title=title and title["name"], who=row["who"] or None, text=row["text"] or "",
                folder={r for r in config.roots() for p in paths if p == r or config.inside(p, [r])} or None,
                files=len(files) or None, size=sum(f["size"] or 0 for f in files) / 1e9 if files else None)


def fits(condition, known):
    have, op, value = known[condition["field"]], condition["op"], condition["value"]
    if have is None:
        return False
    if op in CHOICE:
        return bool(({have} if isinstance(have, str) else have) & {*value}) == (op == "is")
    if op in TEXT:
        return (value.casefold() in have.casefold()) == (op == "has")
    return have > value if op == "over" else have < value


def decide(row, rules=None, ask=None, auto=None, types=None):
    """-> (action, the rule that decided or None). The last four are the settings, unless others are to be tried."""
    rules, ask, auto, types = (config.get(k) if v is None else v for k, v in (("issue_rules", rules), ("issues_approval", ask), ("issues_auto", auto), ("issue_types", types)))
    known = facts(row)
    for rule in rules:
        if rule["on"] and all(fits(c, known) for c in rule["conditions"]):
            return rule["action"], rule
    return "ask" if ask else "repair" if auto and row["type"] in types else "list", None
