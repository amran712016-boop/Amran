"""يبني posts.json لصفحة مكتبة المنشورات من ملفات content-guide/posts.

الاستخدام: python3 content-guide/page/build.py
رقم المنشور هو ترتيبه في ملفه، والـ id مأخوذ من نص المنشور نفسه،
فعلامات "نشرته" المحفوظة في الصفحة تبقى صح لو تغير ترتيب الملفات.
"""
import hashlib
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
POSTS = os.path.join(HERE, "..", "posts")
TYPES = [("t", "tech"), ("d", "diaries"), ("o", "opinions"), ("c", "criticism"), ("b", "benefits")]

rows = []
for code, name in TYPES:
    text = open(os.path.join(POSTS, name + ".txt"), encoding="utf-8").read()
    posts = [p.strip() for p in re.split(r"^===\s*$", text, flags=re.M) if p.strip()]
    for number, post in enumerate(posts, 1):
        digest = hashlib.sha1(post.encode("utf-8")).hexdigest()[:10]
        rows.append({"id": f"{code}-{digest}", "t": code, "n": number, "x": post})

ids = [r["id"] for r in rows]
assert len(ids) == len(set(ids)), "فيه منشورين بنفس النص"
with open(os.path.join(HERE, "posts.json"), "w", encoding="utf-8") as f:
    f.write("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n")
print(len(rows), "منشور في posts.json")
