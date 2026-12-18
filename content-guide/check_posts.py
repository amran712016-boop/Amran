"""يفحص منشورات اكس قبل النشر.

الاستخدام: python3 content-guide/check_posts.py posts.txt
          python3 content-guide/check_posts.py posts.txt --long
المنشورات في الملف يفصل بينها سطر فيه === بس.

لكل منشور يطبع: عدد الحروف ونوعه (قصير لين 140 حرف، متوسط لين 280، طويل فوقها)،
وطول السطر الاول، واي فاصلة او تشكيل او همزة على الالف.

بدون --long: المنشور الاطول من 280 حرف مشكلة، لانه ما يظهر كامل بدون "عرض المزيد".
مع --long (للحساب البريميوم): الطويل مسموح، بس يطبع اخر سطر يبان كامل قبل "عرض المزيد"
عشان تتاكد ان اول 280 حرف فيها الشي اللي يخلي القارئ يكمل.
"""
import re
import sys

LIMIT = 280
SHORT = 140
DIACRITICS = re.compile(r"[\u064B-\u0652\u0670]")
HAMZA_ALEF = re.compile(r"[أإآ]")


def kind(post: str) -> str:
    if len(post) <= SHORT:
        return "قصير"
    return "متوسط" if len(post) <= LIMIT else "طويل"


def check(post: str, allow_long: bool) -> list[str]:
    problems = []
    if len(post) > LIMIT and not allow_long:
        problems.append(f"اطول من {LIMIT} حرف")
    if "،" in post or "," in post:
        problems.append("فيه فاصلة")
    if DIACRITICS.search(post):
        problems.append("فيه تشكيل")
    if HAMZA_ALEF.search(post):
        problems.append("فيه همزة على الالف")
    return problems


def last_visible_line(post: str) -> str:
    """اخر سطر يبان كامل في اول 280 حرف."""
    visible = post[:LIMIT]
    if len(post) > LIMIT and post[LIMIT] != "\n":
        visible = visible[: visible.rfind("\n")]
    lines = [line for line in visible.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def main() -> None:
    args = sys.argv[1:]
    allow_long = "--long" in args
    files = [a for a in args if a != "--long"]
    if len(files) != 1:
        sys.exit("الاستخدام: python3 content-guide/check_posts.py posts.txt [--long]")
    text = open(files[0], encoding="utf-8").read()
    posts = [p.strip("\n") for p in re.split(r"^===\s*$", text, flags=re.M) if p.strip()]
    counts = {"قصير": 0, "متوسط": 0, "طويل": 0}
    bad = 0
    for number, post in enumerate(posts, 1):
        first_line = post.splitlines()[0]
        problems = check(post, allow_long)
        bad += bool(problems)
        counts[kind(post)] += 1
        status = "تمام" if not problems else " و ".join(problems)
        print(f"{number}) {len(post)} حرف ({kind(post)})، السطر الاول {len(first_line)} حرف: {status}")
        if allow_long and len(post) > LIMIT:
            print(f"   يبان قبل عرض المزيد لين: {last_visible_line(post)}")
    summary = "، ".join(f"{name} {n}" for name, n in counts.items())
    print(f"\n{len(posts)} منشور: {summary}. فيها مشاكل: {bad}")


if __name__ == "__main__":
    main()
