import re


def test_desk_html_is_served(client):
    response = client.get("/app/")
    assert response.status_code == 200
    assert "Entagon" in response.text
    assert "app.js" in response.text
    assert 'lang="en"' in response.text


def test_root_redirects_to_the_desk(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/app/"


def test_desk_assets_are_served(client):
    css = client.get("/app/app.css")
    assert css.status_code == 200
    assert "--accent" in css.text
    assert "--bg:" in css.text

    app_js = client.get("/app/app.js")
    assert app_js.status_code == 200
    assert "mountDesk" in app_js.text

    view = client.get("/app/js/views/home.js")
    assert view.status_code == 200
    assert "Every position, every platform, one command surface." in view.text


def test_phone_stat_cards_use_compact_rows(client):
    css = client.get("/app/app.css").text
    match = re.search(r"@media \(max-width: 420px\) \{(.*?)\n\}", css, re.S)
    assert match, "phone breakpoint is missing from the desk stylesheet"
    block = match.group(1)
    assert "grid-template-columns: minmax(0, 1fr);" in block
    assert '"label value"' in block
    assert '"meta meta"' in block
    assert ".stat__value" in block


def test_desk_does_not_expose_api_without_a_token(client):
    response = client.get("/api/v1/overview")
    assert response.status_code == 401
