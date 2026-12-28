# -*- coding: utf-8 -*-
import xbmc
import xbmcgui

from providerModules.a4kNewsgroups import common

NEWZNAB_SLOT_COUNT = 5


def _get_set_setting(header, setting):
    kb = xbmc.Keyboard(str(common.get_setting(setting) or ""), header)
    kb.doModal()
    if kb.isConfirmed():
        common.set_setting(setting, kb.getText().strip())
    else:
        raise ValueError


def _has_easynews_credentials():
    return bool(common.get_setting("easynews.username") and common.get_setting("easynews.password"))


def _has_any_newznab_slot():
    for slot in range(1, NEWZNAB_SLOT_COUNT + 1):
        if common.get_setting(f"newznab{slot}.url") and common.get_setting(f"newznab{slot}.apikey"):
            return True
    return False


def get_and_store_user_login():
    try:
        _get_set_setting("EasyNews Username", "easynews.username")
        _get_set_setting("EasyNews Password", "easynews.password")
    except ValueError:
        xbmcgui.Dialog().ok(
            "a4kNewsgroups",
            "EasyNews setup was cancelled. You can configure credentials later in provider package settings.",
        )


def get_and_store_newznab_slot(slot=1):
    try:
        _get_set_setting(f"Newznab {slot} Name", f"newznab{slot}.name")
        _get_set_setting(f"Newznab {slot} API URL (e.g. https://api.nzbgeek.info)", f"newznab{slot}.url")
        _get_set_setting(f"Newznab {slot} API Key", f"newznab{slot}.apikey")
        if common.get_setting(f"newznab{slot}.url") and common.get_setting(f"newznab{slot}.apikey"):
            common.set_setting(f"newznab{slot}.enabled", True)
    except ValueError:
        xbmcgui.Dialog().ok(
            "a4kNewsgroups",
            "Newznab setup was cancelled. You can configure indexer slots later in provider package settings.",
        )


def run_setup():
    if _has_easynews_credentials() or _has_any_newznab_slot():
        return
    selection = xbmcgui.Dialog().select(
        "a4kNewsgroups Setup",
        ["Configure Newznab Indexer (Slot 1)", "Configure EasyNews", "Configure Both", "Skip for Now"],
    )
    if selection == 0:
        get_and_store_newznab_slot(1)
    elif selection == 1:
        get_and_store_user_login()
    elif selection == 2:
        get_and_store_newznab_slot(1)
        get_and_store_user_login()


if __name__ != "__main__":
    run_setup()
