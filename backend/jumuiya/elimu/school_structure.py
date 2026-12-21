"""School-section and curriculum defaults for the Elimu establishment wizard.

The catalogue is a starting point, not a claim that every school must offer
every listed learning area. Schools choose the subjects they actually teach.
"""

SECTION_DEFINITIONS = {
    "ecd": {
        "label": "Early Childhood Development (ECD)",
        "levels": ["PP1", "PP2"],
    },
    "primary": {
        "label": "Primary School",
        "levels": [f"Grade {grade}" for grade in range(1, 7)],
    },
    "junior_secondary": {
        "label": "Junior Secondary",
        "levels": [f"Grade {grade}" for grade in range(7, 10)],
    },
    "senior_secondary": {
        "label": "Senior Secondary",
        "levels": [f"Grade {grade}" for grade in range(10, 13)],
    },
}

COURSES_BY_LEVEL = {
    "PP1": [
        "Language Activities", "Mathematical Activities",
        "Environmental Activities", "Psychomotor and Creative Activities",
        "Religious Education Activities",
    ],
    "PP2": [
        "Language Activities", "Mathematical Activities",
        "Environmental Activities", "Psychomotor and Creative Activities",
        "Religious Education Activities",
    ],
    **{
        f"Grade {grade}": [
            "English", "Kiswahili", "Mathematics",
            "Environmental Activities" if grade <= 3 else "Science and Technology",
            "Social Studies", "Creative Arts", "Religious Education",
            "Agriculture and Nutrition",
            "Kenyan Sign Language",
        ]
        for grade in range(1, 7)
    },
    **{
        f"Grade {grade}": [
            "English", "Kiswahili", "Mathematics", "Integrated Science",
            "Agriculture", "Social Studies", "Pre-Technical Studies",
            "Creative Arts and Sports", "Religious Education",
            "Business Studies", "Computer Science", "Foreign Languages",
        ]
        for grade in range(7, 10)
    },
    **{
        f"Grade {grade}": [
            "English", "Kiswahili", "Mathematics", "Advanced Mathematics", "Biology", "Chemistry",
            "Physics", "General Science", "Agriculture", "Computer Studies",
            "Business Studies", "Geography", "History and Citizenship",
            "Christian Religious Education", "Islamic Religious Education",
            "Hindu Religious Education", "Literature in English",
            "French", "German", "Arabic", "Music and Dance",
            "Theatre and Film", "Fine Arts", "Sports and Recreation",
        ]
        for grade in range(10, 13)
    },
}

SENIOR_PATHWAYS = [
    {
        "id": "stem",
        "label": "STEM",
        "courses": [
            "Advanced Mathematics", "Biology", "Chemistry", "Physics",
            "General Science", "Computer Studies", "Agriculture",
        ],
    },
    {
        "id": "social_sciences",
        "label": "Social Sciences",
        "courses": [
            "Geography", "History and Citizenship", "Business Studies",
            "Literature in English", "French", "German", "Arabic",
        ],
    },
    {
        "id": "arts_sports",
        "label": "Arts and Sports Science",
        "courses": [
            "Music and Dance", "Theatre and Film", "Fine Arts",
            "Sports and Recreation",
        ],
    },
]


def school_setup_catalog():
    """Return JSON-safe options for the setup wizard."""
    return {
        "sections": [
            {"id": section_id, "label": definition["label"], "levels": definition["levels"]}
            for section_id, definition in SECTION_DEFINITIONS.items()
        ],
        "courses_by_level": COURSES_BY_LEVEL,
        "senior_pathways": SENIOR_PATHWAYS,
    }


def levels_for_sections(sections):
    levels = []
    for section_id in sections:
        definition = SECTION_DEFINITIONS.get(section_id)
        if definition:
            levels.extend(definition["levels"])
    return levels


def school_type_for_sections(sections):
    if len(sections) > 1:
        return "comprehensive"
    return sections[0] if sections else "custom"
