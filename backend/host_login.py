"""Ask this machine's own PAM setup whether a password is right.

accounts.py runs this text with the server's Python, inside the server's file system. It
therefore stands alone and also has to run on old versions (Python 2.7 and later). The
request is one line of JSON on stdin and the answer is the last line on stdout.
"""

import ctypes
import json
import os
import re
import signal
import subprocess
import sys


# The first one that exists is used. "d-aquila" is there for sites that want their own rules.
SERVICES = ("d-aquila", "sshd", "login")

ECHO_OFF, ECHO_ON = 1, 2
SUCCESS, BUF_ERR, AUTHINFO_UNAVAIL, NEW_AUTHTOK_REQD, ACCT_EXPIRED, CONV_ERR = 0, 5, 9, 12, 13, 19
WRONG_PASSWORD = (6, 7, 8, 10, 11)  # PERM_DENIED, AUTH_ERR, CRED_INSUFFICIENT, USER_UNKNOWN, MAXTRIES
DISALLOW_NULL_AUTHTOK = 1
ITEM_USER, ITEM_TTY, ITEM_RHOST = 2, 3, 4

HOME_SECONDS = 15

SECOND_FACTOR = re.compile(b"one.?time|otp|code|token|second factor|duo", re.IGNORECASE)


class Message(ctypes.Structure):
    _fields_ = [("style", ctypes.c_int), ("text", ctypes.c_char_p)]


class Response(ctypes.Structure):
    _fields_ = [("text", ctypes.c_void_p), ("code", ctypes.c_int)]


Talk = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.POINTER(Message)),
    ctypes.POINTER(ctypes.POINTER(Response)),
    ctypes.c_void_p,
)


class Conversation(ctypes.Structure):
    _fields_ = [("talk", Talk), ("data", ctypes.c_void_p)]


def load_pam():
    pam = ctypes.CDLL("libpam.so.0")
    pam.pam_start.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(Conversation), ctypes.POINTER(ctypes.c_void_p),
    ]
    pam.pam_set_item.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
    pam.pam_get_item.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p)]
    for name in ("pam_authenticate", "pam_acct_mgmt", "pam_end"):
        getattr(pam, name).argtypes = [ctypes.c_void_p, ctypes.c_int]
    return pam


def pick_service():
    for name in SERVICES:
        if os.path.exists("/etc/pam.d/" + name):
            return name
    raise RuntimeError("no PAM service")


def check_password(pam, service, user, password, peer):
    libc = ctypes.CDLL(None)
    libc.calloc.restype = ctypes.c_void_p
    libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
    libc.strdup.restype = ctypes.c_void_p
    libc.strdup.argtypes = [ctypes.c_char_p]
    asked = {"password": False, "more": False}

    def talk(count, messages, responses, _data):
        address = libc.calloc(count, ctypes.sizeof(Response))
        if not address:
            return BUF_ERR
        answers = ctypes.cast(address, ctypes.POINTER(Response))
        for index in range(count):
            style = messages[index].contents.style
            if style not in (ECHO_OFF, ECHO_ON):
                continue  # A notice, not a question.
            text = messages[index].contents.text or b""
            known = not asked["password"] or b"assword" in text
            if style == ECHO_ON or SECOND_FACTOR.search(text) or not known:
                asked["more"] = True
                return CONV_ERR
            asked["password"] = True
            answers[index].text = libc.strdup(password)
        responses[0] = answers
        return SUCCESS

    conversation = Conversation(Talk(talk), None)
    handle = ctypes.c_void_p()
    if pam.pam_start(service.encode(), user, ctypes.byref(conversation), ctypes.byref(handle)) != SUCCESS:
        return "error", 0
    pam.pam_set_item(handle, ITEM_TTY, b"d-aquila")
    if peer:
        pam.pam_set_item(handle, ITEM_RHOST, peer)

    code = pam.pam_authenticate(handle, DISALLOW_NULL_AUTHTOK)
    if code == SUCCESS:
        # The password is right. Now the rules about who may use this server.
        code = pam.pam_acct_mgmt(handle, DISALLOW_NULL_AUTHTOK)
        result = {SUCCESS: "ok", NEW_AUTHTOK_REQD: "renew"}.get(code, "refused")
        checked = ctypes.c_char_p()
        pam.pam_get_item(handle, ITEM_USER, ctypes.byref(checked))
        if result == "ok" and checked.value != user:
            result = "error"  # A module turned this into the login of someone else.
    elif asked["more"]:
        result = "more"
    elif code in WRONG_PASSWORD:
        result = "wrong"
    elif code in (NEW_AUTHTOK_REQD, ACCT_EXPIRED):
        result = "renew" if code == NEW_AUTHTOK_REQD else "refused"
    else:
        result = "unavailable" if code == AUTHINFO_UNAVAIL else "error"
    pam.pam_end(handle, code)
    return result, code


def session_rules(service, depth=0):
    """Yield the session lines of a PAM service, following its includes."""
    try:
        with open(os.path.join("/etc/pam.d", service)) as stream:
            lines = stream.read().splitlines()
    except (IOError, OSError, UnicodeDecodeError):
        return
    for line in lines:
        words = line.split("#")[0].split()
        if len(words) < 2:
            continue
        included = words[1] if words[0] == "@include" else ""
        if words[0].lstrip("-") == "session":
            if words[1] in ("include", "substack"):
                included = words[-1]
            else:
                yield words
        if included and depth < 5:
            for rule in session_rules(included, depth + 1):
                yield rule


def make_home(user, home, service):
    """Create a missing home folder, on servers that do so at the first login."""
    if not home.startswith("/"):
        return
    for words in session_rules(service):
        if not any("mkhomedir.so" in word for word in words):
            continue
        if os.path.isdir(home):
            return
        options = dict(word.split("=", 1) for word in words if "=" in word and not word.startswith("["))
        for helper in ("/usr/sbin/mkhomedir_helper", "/sbin/mkhomedir_helper"):
            if os.path.exists(helper):
                command = [helper, user, options.get("umask", "0077"), options.get("skel", "/etc/skel")]
                with open(os.devnull, "r+") as nothing:
                    subprocess.call(command, stdin=nothing, stdout=nothing, stderr=nothing)
                return


def answer(result):
    print("\n" + json.dumps(result))
    sys.stdout.flush()


def main():
    request = json.loads(sys.stdin.readline())
    pam = load_pam()
    service = pick_service()
    if request["op"] == "ready":
        return answer({"result": "ready", "service": service})
    user = request["user"].encode("utf-8")
    result, code = check_password(
        pam, service, user, request["password"].encode("utf-8"), request.get("peer", "").encode("utf-8")
    )
    answer({"result": result, "service": service, "code": code})
    if result == "ok":
        # A file server that does not respond must not keep people out, so this ends the program in time.
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.alarm(HOME_SECONDS)
        make_home(request["user"], request.get("home", ""), service)


if __name__ == "__main__":
    main()
