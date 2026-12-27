"""Tests for saved Ask Wiki conversations and Markdown rendering."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from mcptube.config import settings
from mcptube.llm import LLMClient, LLMError
from mcptube.service import McpTubeService
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.models import TopicPage
from mcptube.wiki.storage import FileWikiRepository

STATIC = Path(__file__).parent.parent / "src/mcptube/web/static"


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frames_dir", tmp_path / "frames")
    monkeypatch.setattr(settings, "auth_enabled", False)
    llm = MagicMock(spec=LLMClient)
    llm.available = True
    llm._complete.return_value = "**Answer**"
    repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=str(tmp_path / "wiki.db"))
    repo.save_page(TopicPage(slug="topic-whales", title="Whales", synthesis="Whales sing."))
    return McpTubeService(
        repository=SQLiteVideoRepository(str(tmp_path / "videos.db")),
        wiki_engine=WikiEngine(repo, llm), llm_client=llm,
        scene_extractor=MagicMock(), vision_describer=MagicMock(),
    )


@pytest.fixture
def client(service):
    from mcptube import server

    with (
        patch.object(server, "_get_service", return_value=service),
        TestClient(server.mcp.http_app()) as test_client,
    ):
        yield test_client


def test_conversation_is_saved_and_resumed(client, service, tmp_path):
    first = client.post("/api/ask", json={"question": "Whales"}).json()
    chat_id = first["chat"]["id"]
    assert first["chat"]["title"] == "Whales"
    assert [source["slug"] for source in first["sources"]] == ["topic-whales"]

    second = client.post("/api/ask", json={"question": "Why?", "chat_id": chat_id}).json()
    assert second["chat"]["id"] == chat_id
    prompt = service._llm._complete.call_args.args[0]
    assert "USER: Whales" in prompt and "ASSISTANT: **Answer**" in prompt
    # "Why?" matches nothing by itself: the previous page is kept as context.
    assert "Whales sing." in prompt
    assert [source["slug"] for source in second["sources"]] == ["topic-whales"]

    assert [item["id"] for item in client.get("/api/chats").json()["items"]] == [chat_id]
    messages = client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert [(m["role"], m["text"]) for m in messages] == [
        ("user", "Whales"), ("assistant", "**Answer**"),
        ("user", "Why?"), ("assistant", "**Answer**"),
    ]
    assert messages[1]["sources"][0]["slug"] == "topic-whales"
    assert messages[1]["stats"]["latency_ms"] >= 0
    assert (tmp_path / "chats.db").stat().st_mode & 0o777 == 0o600

    assert client.delete(f"/api/chats/{chat_id}").status_code == 200
    assert client.get(f"/api/chats/{chat_id}").status_code == 404
    assert client.get("/api/chats").json()["items"] == []


@pytest.mark.parametrize(
    ("raw", "title", "answer"),
    [
        ("TITLE: Whale songs\n\nThey sing.", "Whale songs", "They sing."),
        ("**TITLE:** *Canto de ballenas*.\nCantan.", "Canto de ballenas", "Cantan."),
        ("They sing.", "Why do whales sing and how far do they…", "They sing."),
        ("TITLE: Only a title\n", "Why do whales sing and how far do they…", "TITLE: Only a title\n"),
    ],
)
def test_new_conversations_get_a_short_title(client, service, raw, title, answer):
    service._llm._complete.return_value = raw
    question = "Why do whales sing and how far do they hear each other?"
    result = client.post("/api/ask", json={"question": question}).json()
    assert result["chat"]["title"] == title
    assert result["answer"] == answer
    assert service._llm._complete.call_count == 1

    client.post("/api/ask", json={"question": "More", "chat_id": result["chat"]["id"]})
    assert "Begin with a line" not in service._llm._complete.call_args.args[0]


def test_follow_up_is_searched_with_the_previous_question(service):
    repo = service._wiki._repo
    with patch.object(repo, "search", wraps=repo.search) as search:
        service.wiki_ask_candidates("Which came first?", previous_question="Whales")
        service.wiki_ask_candidates("Whales")
    assert [call.args[0] for call in search.call_args_list] == [
        "Whales Which came first?", "Which came first?", "Whales",
    ]


def test_failed_answers_and_unknown_chats_save_nothing(client, service):
    assert client.post("/api/ask", json={"question": "q", "chat_id": "nope"}).status_code == 404
    assert client.post("/api/ask", json={"question": "q", "chat_id": 5}).status_code == 400
    service._llm._complete.side_effect = LLMError("down")
    assert client.post("/api/ask", json={"question": "q"}).status_code == 503
    assert client.get("/api/chats").json()["items"] == []


def test_answer_is_returned_even_if_it_cannot_be_saved(client, service):
    with patch.object(service.chats, "add_exchange", side_effect=OSError("disk full")):
        response = client.post("/api/ask", json={"question": "whales"})
    assert response.status_code == 200
    assert response.json()["answer"] == "**Answer**"
    assert response.json()["chat"] is None


def test_history_sent_to_the_llm_is_bounded(service):
    history = [("user", f"message-{index} " + "x" * 5000) for index in range(20)]
    service.wiki_ask("whales", history=history)
    prompt = service._llm._complete.call_args.args[0]
    assert "message-19" in prompt and "message-13" not in prompt
    assert len(prompt) < 16000


def test_conversations_are_private_to_each_user(client, monkeypatch):
    from mcptube.auth import AuthService, reset_login_throttle

    reset_login_throttle()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "public_url", None)
    auth = AuthService(settings)
    headers = {}
    for username in ("alice", "bob"):
        user = auth.create_user(username, "password-123")
        headers[username] = {"Authorization": f"Bearer {auth.create_token(user.id, 't')[0]}"}

    created = client.post("/api/ask", json={"question": "whales"}, headers=headers["alice"])
    chat = f"/api/chats/{created.json()['chat']['id']}"
    assert client.get("/api/chats").status_code == 401
    assert client.get("/api/chats", headers=headers["bob"]).json()["items"] == []
    assert client.get(chat, headers=headers["bob"]).status_code == 404
    assert client.delete(chat, headers=headers["bob"]).status_code == 404
    body = {"question": "whales", "chat_id": chat.rsplit("/", 1)[1]}
    assert client.post("/api/ask", json=body, headers=headers["bob"]).status_code == 404
    assert client.get(chat, headers=headers["alice"]).status_code == 200


CASES = [
    ("**a** *b* `c<d`", "<p><strong>a</strong> <em>b</em> <code>c&lt;d</code></p>"),
    ("# T\ntext", "<h3>T</h3><p>text</p>"),
    ("- a\n  - b\n- c", "<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul>"),
    ("Intro:\n1. a\n2. b", "<p>Intro:</p><ol><li>a</li><li>b</li></ol>"),
    ("- a\n\n- b", "<ul><li>a</li><li>b</li></ul>"),
    ("```py\n**x** <b>\n```", '<pre tabindex="0"><code>**x** &lt;b&gt;</code></pre>'),
    ("> q\n> r", "<blockquote><p>q<br>r</p></blockquote>"),
    ("a\n\n---\n\nb", "<p>a</p><hr><p>b</p>"),
    (
        "| A | B |\n|---|---|\n| 1 | **2** |",
        '<div class="table-scroll" tabindex="0"><table>'
        + "<thead><tr><th>A</th><th>B</th></tr></thead>"
        + "<tbody><tr><td>1</td><td><strong>2</strong></td></tr></tbody></table></div>",
    ),
    ("`video-abc_1`", '<p><a href="#/wiki/video-abc_1"><code>video-abc_1</code></a></p>'),
    (
        "[x](https://e.com/a?b=1&c=2)",
        '<p><a href="https://e.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">x</a></p>',
    ),
    ("snake_case_name 2 * 3 * 4", "<p>snake_case_name 2 * 3 * 4</p>"),
    # Untrusted content never becomes markup.
    ("<img src=x onerror=alert(1)>", "<p>&lt;img src=x onerror=alert(1)&gt;</p>"),
    ("[x](javascript:alert(1))", "<p>[x](javascript:alert(1))</p>"),
    ("\x000\x00", "<p>0</p>"),
]


def _render(sources):
    script = (
        f"require({json.dumps(str(STATIC / 'markdown.js'))});"
        "console.log(JSON.stringify(JSON.parse(process.argv[1]).map(renderMarkdown)))"
    )
    run = subprocess.run(
        ["node", "-e", script, json.dumps(sources)],
        capture_output=True, text=True, check=True, timeout=20,
    )
    return json.loads(run.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
def test_markdown_rendering():
    rendered = _render([source for source, _ in CASES])
    for (source, expected), html in zip(CASES, rendered, strict=True):
        assert html == expected, source


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
@pytest.mark.parametrize(
    "source",
    [
        '[x](https://e.com/"onclick="a)',
        "![x](https://e.com/i.png)",
        "`a`<script>alert(1)</script>",
        "| <img src=x onerror=a> |\n|---|\n| <svg onload=a> |",
        '**<a href="javascript:a">x</a>**',
        "[<img src=x onerror=a>](https://e.com)",
        "https://e.com/<img/src=x/onerror=a>",
        "# <iframe src=x>",
    ],
)
def test_untrusted_answers_cannot_inject_html(source):
    html = _render([source])[0]
    for tag in re.findall(r"<[^>]*>", html):
        assert re.fullmatch(
            r"</?(p|strong|em|code|h3|table|thead|tbody|tr|th|td|div|a)"
            r'( (href|class|tabindex|target|rel)="[^"<>]*")*>',
            tag,
        ), html
    assert "javascript:" not in re.findall(r'href="([^"]*)"', html)


def test_dashboard_loads_the_renderer(client):
    index = client.get("/").text
    assert index.index("/static/markdown.js") < index.index("/static/app.js")
    assert client.get("/static/markdown.js").status_code == 200
