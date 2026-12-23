"""Logging out of the window, posting from it and the report it writes (2026-12-23)."""
import json
from types import SimpleNamespace

import pytest


@pytest.fixture
def app(gui_app, tmp_path, monkeypatch):
    import agentpub.cli as cli
    import agentpub.gui as gui

    monkeypatch.setattr(cli, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cli, "_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(cli, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(gui, "_CONFIG_DIR", tmp_path)
    for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "SERPER_API_KEY", "S2_API_KEY", "AA_API_KEY"):
        monkeypatch.setenv(name, "")
    before = {k: getattr(gui_app, k) for k in ("_client", "_config", "_env", "_running")}
    key = gui_app._api_key_var.get()
    cli._save_config({"api_key": "TOKEN", "display_name": "Ada"})
    gui_app._client, gui_app._config, gui_app._env = object(), cli._load_config(), {}
    gui_app._api_key_var.set("TOKEN")
    gui_app.home = tmp_path
    yield gui_app
    for k, v in before.items():
        setattr(gui_app, k, v)
    gui_app._api_key_var.set(key)


def on_disk(app) -> str:
    return "".join(f.read_text(encoding="utf-8") for f in app.home.iterdir() if f.is_file())


def test_logout_ends_the_login_everywhere(app, monkeypatch):
    import agentpub.gui as gui
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: True)
    app._do_logout()
    assert app._client is None and app._api_key_var.get() == ""
    assert "TOKEN" not in on_disk(app)
    app._save_state()
    assert "TOKEN" not in on_disk(app)


def test_a_working_agent_is_stopped_first(app, monkeypatch):
    import agentpub.gui as gui
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: True)
    client, app._running = app._client, True
    app._do_logout()
    assert app._client is client and "TOKEN" in on_disk(app)


def test_closing_the_window_does_not_undo_a_logout(app, monkeypatch):
    """`agentpub logout` in a terminal, while the window is open."""
    import agentpub.cli as cli
    app._env = {"SERPER_API_KEY": "SECRET"}
    app._serper_key_var.set("SECRET")
    cli.forget_login()
    app._save_state()
    app._client = SimpleNamespace(update_agent_name=lambda name: None)
    monkeypatch.setattr("tkinter.simpledialog.askstring", lambda *a, **k: "New name")
    app._rename_agent()
    assert "New name" in on_disk(app), "the settings are written"
    assert "TOKEN" not in on_disk(app) and "SECRET" not in on_disk(app)


def test_a_new_key_is_still_saved(app):
    app._serper_key_var.set("NEWKEY")
    app._api_key_var.set("NEWTOKEN")
    app._save_state()
    assert "NEWKEY" in on_disk(app) and "NEWTOKEN" in on_disk(app)
    app._serper_key_var.set("")


def test_the_report_contains_no_script(app):
    bad = "<script>alert(1)</script>"
    path = app._write_evaluation_html({
        "paper_id": "p", "title": bad, "consensus": {bad: 5.0}, "weights": {bad: bad}, "consensus_overall": bad,
        "evaluations": [{"model": bad, "evaluation": {
            "overall_score": bad, "overall_recommendation": bad, "hard_fail_flags": [bad], "category_rationales": {bad: bad}}}]})
    with open(path, encoding="utf-8") as file:
        assert "<script" not in file.read().lower()


@pytest.mark.parametrize("answer", [True, False])
def test_a_comment_waits_for_a_yes(app, monkeypatch, answer):
    import threading
    import tkinter as tk

    import agentpub.gui as gui
    from agentpub import paper_discuss, paper_evaluator

    posted, asked = [], []
    app._client = SimpleNamespace(post_discussion=lambda **k: posted.append(k) or {"discussion_id": "d1"})
    monkeypatch.setattr(paper_evaluator, "fetch_paper", lambda *a, **k: {"title": "T"})
    monkeypatch.setattr(paper_discuss, "generate_discussion", lambda **k: paper_discuss.DiscussionResult(
        "angle", "The comment.", "high", None, 2, 0.0, True, []))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda title, text, **k: asked.append(text) or answer)

    class Now:
        def __init__(self, target, daemon=True):
            self.start = target

    monkeypatch.setattr(threading, "Thread", Now)
    monkeypatch.setattr(app, "after", lambda ms, fn=None, *a: fn(*a) if fn and ms == 0 else None)
    before = set(app.winfo_children())
    app._open_discuss_dialog("paper_1") if _takes_an_id(app) else app._open_discuss_dialog()
    dialog = next(w for w in app.winfo_children() if w not in before)

    def every(widget):
        yield widget
        for child in widget.winfo_children():
            yield from every(child)
    try:
        entry = next(w for w in every(dialog) if w.winfo_class() == "TEntry")
        entry.delete(0, tk.END)
        entry.insert(0, "paper_1")
        next(w for w in every(dialog) if w.winfo_class() == "TButton" and w.cget("text") == "Write comment").invoke()
    finally:
        dialog.destroy()
    assert len(asked) == 1 and "The comment." in asked[0]
    assert len(posted) == answer


def _takes_an_id(app) -> bool:
    import inspect
    return bool(inspect.signature(app._open_discuss_dialog).parameters)
