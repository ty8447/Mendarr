"""Library categories: extra tabs next to Movies and TV Shows, made of one or more folders inside the root folders."""
import collections, json, os

from . import config, db


def all():
    return [{**c, "folders": json.loads(c["folders"]), "separate": bool(c["separate"])} for c in db.rows("SELECT * FROM categories ORDER BY place, id")]


def get(cid):
    return next((c for c in all() if c["id"] == cid), None)


def within(folders):
    """-> (SQL condition on media m, values): files that are in one of these folders."""
    prefixes = [f.rstrip("/") + "/" for f in folders]
    return "(" + (" OR ".join("substr(m.path, 1, ?)=?" for _ in prefixes) or "0") + ")", [v for p in prefixes for v in (len(p), p)]


def allowed(folder, roots):
    return folder in roots or config.inside(folder, roots)


def validate(data):
    """-> (name, folders, separate) or ValueError."""
    name, folders, roots = data.get("name"), data.get("folders"), config.roots()
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or not name.strip().isprintable():
        raise ValueError("Enter a name of up to 40 characters.")
    if not isinstance(folders, list) or not 0 < len(folders) <= 200 or any(not isinstance(f, str) for f in folders):
        raise ValueError("Choose at least one folder.")
    folders = sorted({"/" + os.path.normpath(f).lstrip("/") for f in folders})
    if bad := [f for f in folders if not allowed(f, roots)]:
        raise ValueError(f"{bad[0]} is outside the root folders.")
    return name.strip(), [f for f in folders if not config.inside(f, folders)], data.get("separate") is True  # a folder covers what is in it


def save(data, cid=None):
    name, folders, separate = validate(data)
    with db.transaction():
        if db.value("SELECT 1 FROM categories WHERE name=? AND id IS NOT ?", name, cid):
            raise ValueError("There is already a category with this name.")
        if cid:
            db.run("UPDATE categories SET name=?, folders=?, separate=? WHERE id=?", name, json.dumps(folders), separate, cid)
            return cid
        if db.value("SELECT COUNT(*) FROM categories") >= 50:
            raise ValueError("There can be up to 50 categories.")
        return db.run("INSERT INTO categories(name, folders, separate, place) VALUES(?,?,?,(SELECT COALESCE(MAX(place), 0) + 1 FROM categories))",
                      name, json.dumps(folders), separate).lastrowid


def arrange(ids):
    with db.transaction():
        for place, cid in enumerate(ids):
            db.run("UPDATE categories SET place=? WHERE id=?", place, cid)


def enforce():
    """Folders that are no longer in a root folder leave their category. Called inside a transaction."""
    roots = config.roots()
    for c in all():
        keep = [f for f in c["folders"] if allowed(f, roots)]
        if not keep:
            db.run("DELETE FROM categories WHERE id=?", c["id"])
        elif keep != c["folders"]:
            db.run("UPDATE categories SET folders=? WHERE id=?", json.dumps(keep), c["id"])


def folders():
    """Folders to choose from, with how many titles are in each. Worked out from the library, so the disks aren't read
    and nothing outside the root folders can show up."""
    roots, count = config.roots(), collections.Counter()
    for t in db.rows("SELECT path FROM titles t WHERE EXISTS (SELECT 1 FROM media WHERE title_id=t.id)"):
        at = os.path.dirname(t["path"])
        while allowed(at, roots):
            count[at] += 1
            at = os.path.dirname(at)
    for r in roots:
        count.setdefault(r, 0)
    return [dict(path=p, titles=n, root=p in roots) for p, n in sorted(count.items(), key=lambda x: x[0].lower().split("/"))][:5000]


def condition(cid=None, kind=None):
    """-> (SQL conditions, values) for one category, or for Movies or TV Shows without the categories kept apart from them."""
    if cid is not None:
        c = get(cid)
        sql, args = within(c["folders"] if c else [])
        return [sql], args
    if kind not in ("movie", "show"):
        return [], []
    apart = [f for c in all() if c["separate"] for f in c["folders"]]
    sql, args = within(apart)
    return ["t.kind=?", "NOT " + sql], [kind, *args]
