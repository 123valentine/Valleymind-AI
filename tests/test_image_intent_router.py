"""Image-intent router regression tests.

Verifies that explicit image-generation prompts always route to the
[image] capability (deterministic P2 detection, before the LLM classifier)
and never fall back to a text-only refusal such as "I can't generate images
directly".
"""


PROMPT = (
    "Generate a hyper-realistic 85mm studio portrait of a futuristic "
    "cybernetic astronaut with a reflective gold visor reflecting a "
    "glowing nebula, dramatic rim lighting, sharp focus"
)


def _caps(message: str) -> list[str]:
    from core.router import get_router

    decision = get_router().classify(message)
    return [c.value for c in decision.capabilities]


def test_hyper_realistic_portrait_routes_to_image():
    """The exact prompt from the live screen recording must route to [image]."""
    caps = _caps(PROMPT)
    assert "image" in caps, f"expected [image], got {caps}"
    # Must NOT fall back to text-only (which would trigger a refusal).
    assert "text" not in caps, f"prompt fell back to text: {caps}"


def test_explicit_image_verbs_route_to_image():
    for phrase in (
        "create a realistic portrait of a cat",
        "draw a futuristic cityscape",
        "render a 3D logo for my startup",
        "paint an oil painting of a mountain landscape",
        "make a poster for a music festival",
        "design a wallpaper of a nebula",
        "sketch a character concept",
    ):
        caps = _caps(phrase)
        assert "image" in caps, f"'{phrase}' -> {caps}"


def test_text_only_prompt_request_stays_text():
    """Asking for a Midjourney/DALL-E prompt is text, not image generation."""
    caps = _caps("write me a Midjourney prompt for a cybernetic astronaut")
    assert caps == ["text"], f"expected [text], got {caps}"


def test_ordinary_chat_stays_text():
    caps = _caps("explain quantum physics in simple terms")
    assert caps == ["text"], f"expected [text], got {caps}"


def test_real_entity_lookup_stays_text():
    """Looking up a real logo/product/photo must not generate a fake image."""
    caps = _caps("show me the Nike logo")
    assert caps == ["text"], f"expected [text], got {caps}"
