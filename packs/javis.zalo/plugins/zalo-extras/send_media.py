"""Send media through the selected live Zalo MCP, with no separate CLI process."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import zalo_cli

# Phần dùng chung (chọn kết nối, dựng lệnh an toàn, chạy tiến trình con, đọc kết quả) nằm ở `server/zalo_cli.py` vì plugin
# phần nhóm (`group.py`) cần y hệt. Các tên dưới đây giữ lại làm điểm nối để test còn thay được từng chỗ chạm thế giới thật.
CONNECTOR_ID = zalo_cli.CONNECTOR_ID
_CLI_PACKAGE = zalo_cli.CLI_PACKAGE
# Trần mỗi lượt. ẢNH theo đúng trần của chính Zalo: app Zalo cho chọn tối đa 50 ảnh một lần gửi, nên trần 10 cũ bắt
# người dùng chia một album thành năm lượt (người dùng báo 07/11/2026; họ sửa tay trong gói thì mỗi lần cập nhật lại
# mất). FILE vẫn 10: file đi qua MCP của lõi, mỗi lượt chờ Zalo báo tải xong có hạn 60 giây (zalo_cli.send_files).
_MAX_ANH = 50
_MAX_FILES = 10
_TIMEOUT = zalo_cli.DEFAULT_TIMEOUT      # tải file lên Zalo có thể lâu, nhưng không lâu vô hạn
_GIAY_MOI_ANH = 6                        # mỗi ảnh quá 10 tấm được chờ thêm chừng này: 50 ảnh chờ tối đa 360 giây

# Đuôi zca-js tải lên như ẢNH (link về ngay qua HTTP). Còn lại là FILE, kể cả .bmp: zca-js coi .bmp là file
# thường, nên đưa nó vào đây là gửi ảnh .bmp cũng treo như file.
_ANH = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_CAN_JAVIS = "0.139.0"                   # bản lõi đầu tiên có zalo_cli.send_files


def _ket_noi_zalo():
    """Các kết nối Zalo đang BẬT, kèm env đã tính sẵn (trong đó có HOME của phiên). Xem `zalo_cli.connections`."""
    return zalo_cli.connections()


def _check():
    if not _ket_noi_zalo():
        return "Connect a Zalo account on the Connections page before sending attachments."
    return None


def _duong_dan_that(p, vault_root):
    """Đường dẫn người gọi đưa vào -> đường dẫn tuyệt đối ĐÃ KIỂM TRA, hoặc (None, lý do).

    Nhận đường dẫn tương đối GỐC VAULT (đúng quy ước Javis vẫn ghi trong chat, vd
    'attachments/anh.jpg') hoặc tuyệt đối. Nhưng dù đường nào thì kết quả cũng PHẢI nằm trong
    vault: thiếu rào này thì một câu chat khéo léo là gửi được /etc/passwd hay file khoá ra
    ngoài qua Zalo, và tin đã gửi thì không thu hồi được.
    """
    raw = str(p or "").strip()
    if not raw:
        return None, "đường dẫn rỗng"
    if not vault_root:
        return None, "chưa biết brain đang dùng nên không kiểm được đường dẫn"
    root = Path(vault_root).resolve()
    cand = Path(raw)
    full = (cand if cand.is_absolute() else root / cand)
    try:
        full = full.resolve()
    except OSError as e:
        return None, f"đường dẫn không hợp lệ ({e})"
    try:
        full.relative_to(root)
    except ValueError:
        return None, f"'{raw}' nằm NGOÀI brain - chỉ gửi được file trong brain"
    if not full.is_file():
        return None, f"không thấy file '{raw}'"
    return full, None


def _han_cho(so_anh: int) -> int:
    """Hạn chờ lệnh gửi ảnh: trần chung cho tới 10 ảnh, thêm _GIAY_MOI_ANH cho mỗi ảnh sau đó (mỗi ảnh tải lên riêng)."""
    return _TIMEOUT + _GIAY_MOI_ANH * max(0, int(so_anh) - 10)


async def _chay(argv, home, timeout=_TIMEOUT):
    """Chạy lệnh con trong HOME của phiên Zalo. Xem `zalo_cli.run` (cờ không cửa sổ console nằm ở đó)."""
    return await zalo_cli.run(argv, home, timeout)


async def _gui_file(conn, thread_id, files, ttype, caption):
    """Send attachments through the core's selected live MCP connection."""
    send_files = getattr(zalo_cli, "send_files", None)
    if send_files is None:
        return False, None, "Update Javis to use live MCP attachment sending."
    return await send_files(conn["id"], conn["home"], thread_id, files, ttype, caption)


async def _send(args, ctx):
    args = args or {}
    error = _check()
    if error:
        return "ERROR: " + error
    thread_id = str(args.get("thread_id") or "").strip()
    if not thread_id:
        return "ERROR: thread_id is required; find the correct chat before sending."
    paths = args.get("paths")
    if isinstance(paths, str):
        paths = [paths]
    paths = [path for path in (paths or []) if str(path or "").strip()]
    if not paths or len(paths) > _MAX_ANH:
        return f"ERROR: send between one and {_MAX_ANH} images, or up to {_MAX_FILES} regular files."
    files = []
    for path in paths:
        full, error = _duong_dan_that(path, ctx.vault_root)
        if error:
            return "ERROR: " + error
        files.append(full)
    image_flags = [path.suffix.lower() in _ANH for path in files]
    if any(image_flags) and not all(image_flags):
        return "ERROR: send images and regular files in separate requests."
    kind = "image" if all(image_flags) else "file"
    if kind == "file" and len(files) > _MAX_FILES:
        return f"ERROR: send up to {_MAX_FILES} regular files per request."
    connections = _ket_noi_zalo()
    connection_id = str(args.get("connection_id") or "").strip()
    if connection_id:
        selected = [connection for connection in connections if connection["id"] == connection_id]
        if not selected:
            return f"ERROR: Zalo connection '{connection_id}' is not enabled."
    elif len(connections) == 1:
        selected = connections
    else:
        return "ERROR: select an explicit connection_id when several Zalo accounts are connected."
    try:
        thread_type = int(args.get("thread_type", 0))
    except (TypeError, ValueError):
        return "ERROR: thread_type must be 0 (private) or 1 (group)."
    if thread_type not in (0, 1):
        return "ERROR: thread_type must be 0 (private) or 1 (group)."
    caption = str(args.get("caption") or "")
    ok, data, error = await _gui_file(selected[0], thread_id, files, thread_type, caption)
    if not ok:
        if zalo_cli.is_timeout(error) or "partial delivery" in str(error).lower() or "uncertain delivery" in str(error).lower():
            return f"ERROR: {error}. Attachments may have arrived; inspect the chat before retrying."
        return f"ERROR: {error}"
    result = {"ok": True, "sent": len(files), "kind": kind, "thread_id": thread_id,
              "thread_type": thread_type, "account": selected[0]["label"],
              "files": [path.name for path in files], "caption": caption}
    if isinstance(data, dict) and isinstance(data.get("messageIds"), list):
        result["messageIds"] = data["messageIds"]
    return json.dumps(result, ensure_ascii=False)


def register(ctx):
    ctx.register_tool(
        name="zalo_send_image",
        description=(
            "Gửi ẢNH (hoặc file) qua Zalo kèm lời nhắn, bằng tài khoản Zalo đã đấu ở trang Kết nối. "
            "Dùng khi cần gửi ảnh vừa tạo, ảnh trong brain, hay file báo cáo - tool zalo_send_message "
            "chỉ gửi được chữ. Tham số: thread_id (lấy từ zalo_search_threads/zalo_list_threads), "
            "paths (danh sách đường dẫn trong brain), caption, thread_type (0=cá nhân, 1=nhóm). "
            f"Một lượt gửi cùng loại: hoặc toàn ảnh (tối đa {_MAX_ANH}), hoặc toàn file (tối đa {_MAX_FILES})."
        ),
        handler=_send, min_mode="full", check_fn=_check,
        schema={
            "type": "object",
            "properties": {
                "thread_id": {"type": "string",
                              "description": "threadId của cuộc chat Zalo (từ zalo_search_threads)"},
                "paths": {"type": "array", "items": {"type": "string"},
                          "description": "Đường dẫn file, tương đối gốc brain (vd attachments/anh.jpg). "
                                         f"Tối đa {_MAX_ANH} ảnh hoặc {_MAX_FILES} file, phải nằm trong brain."},
                "caption": {"type": "string", "description": "Lời nhắn gửi kèm (tuỳ chọn)"},
                "thread_type": {"type": "integer", "enum": [0, 1],
                                "description": "0 = chat cá nhân, 1 = nhóm. Mặc định 0."},
                "connection_id": {"type": "string",
                                  "description": "id kết nối Zalo, chỉ cần khi đã đấu nhiều tài khoản"},
            },
            "required": ["thread_id", "paths"],
        },
    )
