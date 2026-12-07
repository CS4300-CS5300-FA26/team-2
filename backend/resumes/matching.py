import re


def get_resume_skills(skills_text):
    skills = set()
    for entry in re.split(r"[,;\n]+", skills_text):
        skill = entry.strip(" \t\r-•").casefold()
        if skill:
            skills.add(skill)
    return skills


def rank_listings_by_skills(listings, skills):
    patterns = [
        re.compile(rf"(?<![\w+#]){re.escape(skill)}(?![\w+#])")
        for skill in skills
    ]

    def match_count(listing):
        text = f"{listing.title}\n{listing.description}".casefold()
        return sum(1 for pattern in patterns if pattern.search(text))

    return sorted(listings, key=match_count, reverse=True)
