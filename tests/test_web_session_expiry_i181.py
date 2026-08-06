#!/usr/bin/env python3
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_gateway_setup_web as web

class Dummy:
    def __init__(self,sid): self.headers={"Cookie":f"takgw_session={sid}"}


def test_session_timeout_is_one_hour():
    assert web.WEB_SESSION_TIMEOUT_SECONDS == 3600


def test_expired_session_is_rejected_and_removed():
    sid='expired'
    web.AUTH_SESSIONS[sid]={"user":"operator","expires_epoch":time.time()-1}
    original=web.auth_user_in_group
    web.auth_user_in_group=lambda _u: True
    try:
        assert web.Handler.session_user(Dummy(sid)) == ""
        assert sid not in web.AUTH_SESSIONS
    finally: web.auth_user_in_group=original


def test_unexpired_session_is_accepted():
    sid='valid'
    web.AUTH_SESSIONS[sid]={"user":"operator","expires_epoch":time.time()+60}
    original=web.auth_user_in_group
    web.auth_user_in_group=lambda _u: True
    try:
        assert web.Handler.session_user(Dummy(sid)) == "operator"
    finally:
        web.AUTH_SESSIONS.pop(sid,None)
        web.auth_user_in_group=original
