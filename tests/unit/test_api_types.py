from backend.api.typescript import FILE, generate


def test_the_types_of_the_ui_match_the_api():
    assert FILE.read_text(encoding="utf-8") == generate(), "In the folder frontend, run: npm run types"
