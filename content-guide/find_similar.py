"""يقارن منشورات جديدة بمكتبة المنشورات عشان ما نكرر فكرة قديمة.

الاستخدام: python3 content-guide/find_similar.py new.txt
المنشورات في الملف يفصل بينها سطر فيه === بس (نفس check_posts.py).

يقارن كل منشور في new.txt بكل منشور في content-guide/posts/*.txt و content-guide/batch-1.txt،
ويطبع اقرب منشور قديم اذا التشابه عالي. يقارن الحروف بس، فالفكرة نفسها بكلام ثاني
ممكن ما يمسكها: لازم تقرا المنشورات بعينك بعد.
"""
import collections
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
THRESHOLD = 0.35


def split(path: str) -> list[str]:
    text = open(path, encoding="utf-8").read()
    return [p.strip() for p in re.split(r"^===\s*$", text, flags=re.M) if p.strip()]


def grams(post: str, n: int = 4) -> collections.Counter:
    s = re.sub(r"\s+", " ", post)
    return collections.Counter(s[i:i + n] for i in range(len(s) - n + 1))


def cosine(a: collections.Counter, b: collections.Counter) -> float:
    dot = sum(v * b[k] for k, v in a.items() if k in b)
    norm = (sum(v * v for v in a.values()) * sum(v * v for v in b.values())) ** 0.5
    return dot / norm if norm else 0.0


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("الاستخدام: python3 content-guide/find_similar.py new.txt")
    new_path = os.path.abspath(sys.argv[1])
    sources = sorted(glob.glob(os.path.join(HERE, "posts", "*.txt"))) + [os.path.join(HERE, "batch-1.txt")]
    library = []
    for path in sources:
        if os.path.abspath(path) == new_path:
            continue
        name = os.path.splitext(os.path.basename(path))[0]
        for number, post in enumerate(split(path), 1):
            library.append((f"{name} {number}", post, grams(post)))
    for number, post in enumerate(split(new_path), 1):
        g = grams(post)
        score, where, old = max(((cosine(g, og), w, o) for w, o, og in library), default=(0.0, "", ""))
        first = post.splitlines()[0]
        if score >= THRESHOLD:
            print(f"{number}) {first}\n   يشبه {where} ({score:.2f}): {old.splitlines()[0]}")
        else:
            print(f"{number}) {first}: ما يشبه شي في المكتبة")


if __name__ == "__main__":
    main()
