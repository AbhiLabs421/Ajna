"""The presenters. Each is a drawing made of these choices, not a photo of anyone."""

# skin: light, middle, shade. hair: top, bottom. top: colour, darker, what is under it.
AVATARS = {
    "maya": {"about": "long dark hair, maroon jacket", "sex": "female", "voices": ["Heera", "Veena", "Zira", "Samantha"],
             "skin": ["#e6b189", "#cf9468", "#a9704a"], "hair": ["#2b1b2b", "#150c18"], "style": "long",
             "wear": "blazer", "top": ["#a83a55", "#6e2038", "#f7efe1"], "lips": "#b84c55", "bindi": 1, "ears": 1},
    "arjun": {"about": "short hair, beard, teal kurta", "sex": "male", "voices": ["Ravi", "Rishi", "David", "Daniel"],
              "skin": ["#dba67c", "#c18a5e", "#976241"], "hair": ["#2a1f1e", "#120c0c"], "style": "short",
              "wear": "kurta", "top": ["#1f7f7a", "#12504f", "#f3a63b"], "lips": "#a5604f", "male": 1, "beard": 2},
    "zara": {"about": "green headscarf", "sex": "female", "voices": ["Zira", "Heera", "Samantha"],
             "skin": ["#efc3a0", "#dba47d", "#b57c58"], "hair": ["#2f8f6f", "#1b5c49"], "style": "scarf",
             "wear": "blazer", "top": ["#33415f", "#1e2840", "#2a7f64"], "lips": "#b5555a"},
    "nia": {"about": "natural curls, yellow top", "sex": "female", "voices": ["Zira", "Samantha", "Heera"],
            "skin": ["#9a6442", "#7a4a2e", "#54301d"], "hair": ["#2c1d1b", "#140c0b"], "style": "afro",
            "wear": "tee", "top": ["#e9a92f", "#b57a16", "#e9a92f"], "lips": "#8f3b42", "ears": 1},
    "kenji": {"about": "straight fringe, glasses, grey hoodie", "sex": "male", "voices": ["Mark", "David", "Alex"],
              "skin": ["#f4d2ae", "#e2b68c", "#bb8a62"], "hair": ["#23242b", "#0e0f13"], "style": "fringe",
              "wear": "hoodie", "top": ["#6c7488", "#454b5c", "#8d96ab"], "lips": "#b9756a", "male": 1, "glasses": 1},
    "leo": {"about": "sandy curls, stubble, blue shirt", "sex": "male", "voices": ["David", "Mark", "Alex"],
            "skin": ["#fbd9c0", "#eebb9b", "#c68c6c"], "hair": ["#b98149", "#7d5128"], "style": "curls",
            "wear": "kurta", "top": ["#3f73c4", "#284d8a", "#dfe8f7"], "lips": "#c0776b", "male": 1, "beard": 1},
    "grace": {"about": "silver bob, glasses, plum jacket", "sex": "female", "voices": ["Zira", "Samantha", "Heera"],
              "skin": ["#f6d3bb", "#e3b195", "#bb8468"], "hair": ["#dcdde4", "#9b9dab"], "style": "bob",
              "wear": "blazer", "top": ["#5b3f78", "#382549", "#e9e4f2"], "lips": "#b45b60", "glasses": 1, "ears": 1},
    "bolt": {"about": "a robot", "sex": "male", "voices": ["Mark", "David", "Alex"], "robot": 1,
             "skin": ["#eef1f8", "#c3cadb", "#8b94ab"], "hair": ["#f3a63b", "#b8741a"], "top": ["#dfe4ef", "#9aa3b9", "#f3a63b"]},
}
