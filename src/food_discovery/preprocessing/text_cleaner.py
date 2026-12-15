import html


def clean_text(text):
    if text is None:
        return None
    text = html.unescape(text)

    lines = []

    for line in text.splitlines():
        lines.append(" ".join(line.split()))

    return "\n".join(lines).strip()


def clean_content(content):
    content["title"] = clean_text(content["title"])
    content["description"] = clean_text(content["description"])
    content["author"] = clean_text(content["author"])

    return content
