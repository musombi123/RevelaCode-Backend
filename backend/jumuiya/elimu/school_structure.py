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
        "Religious Education Activities", "Indigenous Language Activities",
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
            "English", "Kiswahili / Kenyan Sign Language", "Mathematics",
            "Integrated Science", "Health Education",
            "Pre-Technical and Pre-Career Education", "Social Studies",
            "Christian Religious Education", "Islamic Religious Education",
            "Hindu Religious Education", "Business Studies", "Agriculture",
            "Life Skills Education", "Sports and Physical Education",
            "Visual Arts", "Performing Arts", "Home Science",
            "Computer Science", "Foreign Languages",
        ]
        for grade in range(7, 10)
    },
    **{
        f"Grade {grade}": [
            "English", "Kiswahili / Kenyan Sign Language",
            "Core Mathematics", "Essential Mathematics",
            "Community Service Learning (CSL)",
            "Biology", "Chemistry", "Physics", "General Science",
            "Agriculture", "Computer Studies", "Home Science", "Aviation",
            "Building Construction", "Electricity", "Metalwork",
            "Power Mechanics", "Wood Technology", "Media Technology",
            "Marine and Fisheries Technology", "Sports and Recreation",
            "Music and Dance", "Theatre and Film", "Fine Arts",
            "Literature in English", "Indigenous Languages",
            "Fasihi ya Kiswahili", "Sign Language", "Arabic", "French",
            "German", "Mandarin Chinese", "Christian Religious Education",
            "Islamic Religious Education", "Hindu Religious Education",
            "Business Studies", "History and Citizenship", "Geography",
        ]
        for grade in range(10, 13)
    },
}

SENIOR_PATHWAYS = [
    {
        "id": "stem",
        "label": "STEM",
        "courses": [
            "Biology", "Chemistry", "Physics", "General Science",
            "Agriculture", "Computer Studies", "Home Science", "Aviation",
            "Building Construction", "Electricity", "Metalwork",
            "Power Mechanics", "Wood Technology", "Media Technology",
            "Marine and Fisheries Technology",
        ],
    },
    {
        "id": "social_sciences",
        "label": "Social Sciences",
        "courses": [
            "Literature in English", "Indigenous Languages", "Fasihi ya Kiswahili",
            "Sign Language", "Arabic", "French", "German", "Mandarin Chinese",
            "Christian Religious Education", "Islamic Religious Education",
            "Hindu Religious Education", "Business Studies",
            "History and Citizenship", "Geography",
        ],
    },
    {
        "id": "arts_sports",
        "label": "Arts and Sports Science",
        "courses": [
            "Sports and Recreation", "Music and Dance", "Theatre and Film",
            "Fine Arts",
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
