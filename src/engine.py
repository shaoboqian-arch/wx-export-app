# -*- coding: utf-8 -*-
"""导出引擎 —— 封装 V0.0.0 基线的解密/导出逻辑，不改写任何一行解密代码。

对外暴露 status / preflight / export / retry_missing / version。
日期区间口径：**起止都含当天**（内部把结束日 +1 天后传给基线脚本，
因为 fav_export.query() 的 --to 是半开区间）。

绝不覆盖：每次导出在目标文件夹下新建一个带时间戳的批次目录，
目录已存在就继续加序号，绝不复用、绝不往旧批次里写。
补导（retry_missing）是明确例外：写回同一批次目录，只处理未取到原件的条目。

默认短路径（kinds 省略）导出图片、视频文件，并把文本（type=1）和
链接卡片（type=5）写入清单，不另落单文件。文本/链接不走 resolve_item。
kinds=link 在核心里仍表示 type=14 聊天记录打包，不是公众号文章。


实现已拆分到 ``engine_pkg/``；本文件静态 re-export 全部原有符号并通过 _facade() 动态回查支持 monkeypatch。"""

_ENGINE_FACADE = True

import argparse
import contextlib
import csv
import ctypes
import datetime as dt
import glob
import io
import json
import os
import re
import shutil
import sys
import traceback

import export_list as el
import chatrecord as cr
import report_html
import report_md
import sender_archive as sa
from common import core_dir, DEFAULT_KINDS, VERSION, ensure_vendor

from engine_pkg.base import (  # noqa: F401
    EngineError,
    _load,
    _date,
    _range,
    _keys_state,
    _resolve_root,
    _setup,
    _kinds,
    version,
    safe_call,
    _wxkeys,
    candidate_roots,
    probe_env,
    setup_db_keys,
    capture_image_key,
    image_sample_count,
    set_account_root,
    set_image_key_manual,
)
from engine_pkg.chat import (  # noqa: F401
    CHAT_DIR,
    _INVISIBLE,
    _visible,
    _self_of,
    _pack_title,
    _iso,
    _chat_rows,
    _chat_indices,
    _chat_manifest_items,
    _find_pack_html,
    _upgrade_chat_subitem,
)
from engine_pkg.chat_export import _export_chat_records  # noqa: F401
from engine_pkg.query import (  # noqa: F401
    _query_text_links,
    _census_types,
    status,
    preflight,
)
from engine_pkg.state import (  # noqa: F401
    _unique_batch,
    REASONS,
    RETRY_STATE,
    _hide_file,
    _unhide_file,
    _rel_in_batch,
    _abs_in_batch,
    write_retry_state,
    read_retry_state,
    _read_state_table,
    read_batch_rows,
    read_batch_manifest,
    _pending_lids,
    _items_from_report,
    _write_sidecars,
)
from engine_pkg.export_ops import export  # noqa: F401
from engine_pkg.retry_ops import retry_missing  # noqa: F401
