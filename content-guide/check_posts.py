"""يفحص منشورات اكس قبل النشر.

الاستخدام: python3 content-guide/check_posts.py posts.txt
المنشورات في الملف يفصل بينها سطر فيه === بس.

لكل منشور يطبع: عدد الحروف (لازم اقل من 280 عشان يظهر كامل بدون "عرض المزيد")،
وطول السطر الاول، واي فاصلة او تشكيل او همزة على الالف.
"""
import re
import sys

LIMIT = 280
DIACRITICS = re.compile(r"[\u064B-\u0652\u0670]")
HAMZA_ALEF = re.compile(r"[أإآ]")


def check(post: str) -> list[str]:
    problems = []
    if len(post) > LIMIT:
        problems.append(f"اطول من {LIMIT} حرف")
    if "،" in post or "," in post:
        problems.append("فيه فاصلة")
    if DIACRITICS.search(post):
        problems.append("فيه تشكيل")
    if HAMZA_ALEF.search(post):
        problems.append("فيه همزة على الالف")
    return problems


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("الاستخدام: python3 content-guide/check_posts.py posts.txt")
    text = open(sys.argv[1], encoding="utf-8").read()
    posts = [p.strip("\n") for p in re.split(r"^===\s*$", text, flags=re.M) if p.strip()]
    for number, post in enumerate(posts, 1):
        first_line = post.splitlines()[0]
        problems = check(post)
        status = "تمام" if not problems else " و ".join(problems)
        print(f"{number}) {len(post)} حرف، السطر الاول {len(first_line)} حرف: {status}")


if __name__ == "__main__":
    main()
