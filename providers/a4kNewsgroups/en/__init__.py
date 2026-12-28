# -*- coding: utf-8 -*-
from . import direct
from . import usenet


def get_torrent():
    return []


def get_hosters():
    return []


def get_adaptive():
    return []


def get_direct():
    return direct.__all__


def get_usenet():
    return usenet.__all__
