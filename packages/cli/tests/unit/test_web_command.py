"""The lines ``hub web`` prints at start (``agent_hub.cli.web_command``)."""

import pytest

from agent_hub.cli.web_command import _startup_lines

MINTED_URL = "http://127.0.0.1:7420/?token=" + "minted"
NEW_ADDRESS = "Open tabs from an earlier run need this new address (use --token-file to keep one)."


@pytest.mark.parametrize(
    ("url", "token_file", "expected"),
    [
        # A token minted for this run: tabs opened with the last one are refused (A3).
        (MINTED_URL, False, [f"agent-hub at {MINTED_URL}", NEW_ADDRESS]),
        # --token-file keeps the token, so the address of open tabs still works.
        (MINTED_URL, True, [f"agent-hub at {MINTED_URL}"]),
        # In a container there is no token: the plain address never changes.
        ("http://127.0.0.1:7420", False, ["agent-hub at http://127.0.0.1:7420"]),
    ],
)
def test_says_open_tabs_need_new_url_when_no_token_file(
    *, url: str, token_file: bool, expected: list[str]
) -> None:
    assert _startup_lines("127.0.0.1", url, 7420, token_file=token_file) == expected


def test_says_open_tabs_need_new_url_after_bound_address_when_not_loopback() -> None:
    lines = _startup_lines("0.0.0.0", MINTED_URL, 7420, token_file=False)  # noqa: S104

    assert lines == [f"agent-hub at {MINTED_URL}", "listening on 0.0.0.0:7420", NEW_ADDRESS]
