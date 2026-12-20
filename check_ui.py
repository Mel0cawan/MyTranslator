"""Teste opcional de interface com Playwright e Edge. Usa uma biblioteca simulada."""
from pathlib import Path
from playwright.sync_api import sync_playwright


def check_ui(browser):
    jobs = [
        {"id": str(i), "name": name, "kind": kind, "course": "Design" if kind == "video" else "",
         "status": status, "source": "en", "target": "pt", "step": "translate", "progress": 0.42,
         "created": 1700000000 - i, "ext": ".pdf", "pages": 1, "error": "Confira o arquivo."}
        for i, (name, kind, status) in enumerate([
            ("Princípios de animação", "video", "processing"),
            ("O jardim das palavras", "image", "ready"),
            ("Manual de fotografia", "document", "ready"),
            ("Teoria das cores", "video", "error"),
            ("Composição visual", "video", "ready"),
            *[(f"Texto {i}", "document", "ready") for i in range(7)],
        ])
    ]
    responses = {
        "languages": {"pt": "Português", "en": "Inglês"},
        "videos": jobs, "restore-warnings": [], "live": {"on": False, "lines": []},
        "live/programs": [], "videos/1/pages.json": {"count": 1, "pages": {"1": []}},
        "gaming": {"on": False},
        "gaming/sources": [{"id": "screen:1", "name": "Monitor 1"}, {"id": "window:2:3", "name": "Demo"}],
    }
    root = "http://127.0.0.1:8765/"

    def respond(route):
        url = route.request.url
        if url == root:
            return route.fulfill(path=Path(__file__).with_name("index.html"), content_type="text/html; charset=utf-8")
        key = url.removeprefix(root + "api/")
        if key == "gaming" and route.request.method == "POST":
            options = route.request.post_data_json
            assert options == {"source": "window:2:3", "target": "pt", "area": "bottom", "background": "dark", "fast": True}
            responses["gaming"] = dict(options, on=True, status="watching", count=2, detected=2, hotkey=True)
        if key == "gaming" and route.request.method == "DELETE":
            responses["gaming"] = {"on": False}
        if key.startswith("files?"):
            return route.fulfill(json={"id": "test"})
        if key in responses:
            return route.fulfill(json=responses[key])
        return route.fulfill(status=204)

    page = browser.new_page(viewport={"width": 1366, "height": 860})
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", errors.append)
    page.route("**/*", respond)
    page.goto(root, wait_until="networkidle")
    page.fill("#search", "animacao")
    assert page.locator(".entry").count() == 1
    page.fill("#search", "")
    page.select_option("#filter", "error")
    assert page.locator(".entry").count() == 1
    page.select_option("#filter", "")
    page.click("#more")
    assert page.locator(".entry").count() == len(jobs)

    for job, target in [(2, "#upload-2:focus"), (1, "#viewer"), (0, "#page-work"), (4, "#page-play")]:
        page.click(f"#job-{job}")
        page.wait_for_selector(target)
        if job == 4:
            for voice, timing in [("dubbed", "dubbed"), ("original", "translated"), ("dubbed", "dubbed")]:
                page.locator(f'#audio input[value="{voice}"]').check()
                track = page.locator("#video track").first
                assert track.get_attribute("src") == f"/api/videos/4/{timing}.vtt"
                assert page.locator("#save-subtitle").get_attribute("href") == f"/api/videos/4/{timing}.srt?download=true"
        page.click(".brand")
    page.click("#theme")
    page.reload(wait_until="networkidle")
    assert page.locator("#theme").get_attribute("aria-pressed") == "true"
    page.click("#theme")
    page.click("#modes .gaming")
    page.select_option("#game-source", "window:2:3")
    page.select_option("#game-area", "bottom")
    page.select_option("#game-engine", "fast")
    assert "CPU" in page.inner_text("#game-engine-hint")
    assert page.input_value("#game-background") == "blur"
    page.select_option("#game-background", "dark")
    page.click("#game-start")
    page.wait_for_selector("#game-stop")
    assert page.locator("#game-source").is_disabled()
    assert page.locator("#game-background").is_disabled() and page.input_value("#game-background") == "dark"
    assert "Ctrl+Alt+F8" in page.inner_text("#game-info")
    responses["gaming"]["status"] = "blocked"
    page.wait_for_function("document.querySelector('#game-detail').textContent.includes('sem bordas')")
    assert "pausada" in page.inner_text("#game-status")
    responses["gaming"]["status"] = "watching"
    responses["gaming"]["addon"] = True
    responses["gaming"]["recent"] = ["Siga-me!", "Vamos embora!"]
    page.wait_for_function("document.querySelector('#game-status').textContent === 'Tradução ligada'")
    assert "ReShade ativo" in page.inner_text("#game-detail")
    page.click("#game-recent summary")
    assert page.locator("#game-recent li").all_text_contents() == ["Siga-me!", "Vamos embora!"]
    page.click("#game-stop")
    page.wait_for_selector("#game-start")
    assert page.locator("#game-recent").is_hidden() and not page.locator("#game-recent li").count()
    page.click('.top a[href="#imagens"]')
    page.select_option("#reading-direction", "rtl")
    with page.expect_request("**/api/files?*") as upload:
        page.set_input_files("#files-input", {"name": "teste.png", "mimeType": "image/png", "buffer": b"test"})
    assert "direction=rtl" in upload.value.url
    page.click('.top a[href="#documentos"]')
    page.wait_for_selector("#reading-field", state="hidden")
    page.click('.top a[href="#videos"]')
    page.click("#create")
    page.wait_for_selector("#playlist-name")
    page.click("#new")
    for width in (320, 390, 768, 820, 1024, 1366):
        page.set_viewport_size({"width": width, "height": 844})
        for link in page.locator(".top nav a").all():
            link.click()
            page.wait_for_selector(f'.top nav a[href="{link.get_attribute("href")}"][aria-current]')
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, page.url)
    assert not errors, errors
    print("Interface validada no Edge")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        edge = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            check_ui(edge)
        finally:
            edge.close()
