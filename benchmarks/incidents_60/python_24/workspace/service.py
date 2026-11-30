from rules import MISSING_LABEL

def display_name(user):
    return user.get("name", MISSING_LABEL).strip()
