import os

os.environ.pop("API_KEYS", None)
os.environ["GAME_STUDIO_URL"] = "http://studio.test"
