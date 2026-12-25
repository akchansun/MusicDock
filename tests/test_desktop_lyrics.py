from fastapi.testclient import TestClient

from musicdock.api import create_app


def test_desktop_lyrics_page_is_served():
    app = create_app()
    with TestClient(app) as client:
        page = client.get("/static/desktop-lyrics.html")
        script = client.get("/static/desktop-lyrics.js")
        style = client.get("/static/desktop-lyrics.css")
        home = client.get("/")
        home_js = client.get("/static/app.js")

    assert page.status_code == 200
    assert "桌面歌词" in page.text
    assert "/static/styles.css" in page.text
    assert 'id="lyricsFloat"' in page.text
    assert 'id="nowPlayingCover"' in page.text
    assert "单行" in page.text and "双行" in page.text and "多行" in page.text
    assert 'id="deskRestore"' not in page.text
    assert "打开音乐坞" not in page.text.replace("连按两下打开音乐坞", "")
    assert script.status_code == 200
    assert "renderDesktopLyrics" in script.text
    assert "is-pair" in script.text
    assert "now-playing-line" in script.text
    assert "desktop_lyrics_resize" in script.text
    assert home_js.status_code == 200
    assert "desktop_lyrics_show" in home_js.text
    assert "detachedLyricsReady" in home_js.text
    assert style.status_code == 200
    assert home.status_code == 200
    assert "钉在桌面" in home.text
    assert 'id="playerDesktopLyrics"' in home.text
    assert 'id="playerVolumeRange"' in home.text
    assert 'aria-label="音量"' in home.text
    assert "musicdock.volume" in home_js.text
    assert 'name="theme"' in home.text
    assert "跟随系统" in home.text
    assert "浅色" in home.text
    assert "深色" in home.text
    assert "musicdock.theme" in home_js.text
    assert "ambientRedraw" in home_js.text
    assert 'id="backTop"' in home.text
    assert "返回顶部" in home.text
    assert "bindBackTop" in home_js.text
    assert 'class="phone-tabs"' in home.text
    assert 'id="playerMore"' in home.text
    assert "musicdockHandleBack" in home_js.text
    assert 'id="checkUpdateBtn"' in home.text
    assert "检查更新" in home.text
    assert "checkForUpdate" in home_js.text
    assert "/api/update" in home_js.text
    assert "musicdock.theme" in page.text
