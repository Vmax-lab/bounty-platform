"""站点私有配置。只读取权限为 0600 的普通文件。"""
import json
import os
import stat


def read_private(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError
        data = file.read(limit + 1)
        if len(data) > limit:
            raise ValueError
        return data


def task_admin(root, identity_id):
    """名单不缓存。任一项无效时整份停用。"""
    try:
        ids = json.loads(read_private(root / 'admins.json', 16384))
    except (OSError, ValueError, RecursionError, AttributeError):
        return False
    return (isinstance(ids, list)
            and all(isinstance(key, str) and key.isprintable() and key.split() == [key] for key in ids)
            and identity_id in ids)
