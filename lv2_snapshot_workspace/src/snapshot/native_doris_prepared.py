"""Use the native prepared-statement client through the existing Doris gateway."""

import hashlib
import os
from pathlib import Path
import subprocess

from .paths import DB_LOGIN_PATH


def prepared_mysql_identity(binary):
    path = Path(binary).resolve(strict=True)
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def prepared_mysql_factory(binary, *, login_path=DB_LOGIN_PATH, expected_sha256=None):
    """Read masked login metadata once. The client reads its password from the same login group."""
    driver = str(Path(binary).resolve(strict=True))
    if expected_sha256 is not None and prepared_mysql_identity(driver)['sha256'] != expected_sha256:
        raise ValueError('prepared Doris transport binary differs from its recorded build')
    login_option = '--login-path=' + login_path
    profile = subprocess.check_output(['mysql_config_editor', 'print', login_option],
                                      encoding='utf-8', timeout=10)
    values = {}
    for line in profile.splitlines():
        key, separator, value = line.partition('=')
        key = key.strip()
        if not separator or key not in ('host', 'user', 'port'):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
            value = value[1:-1]
        if not value or any(character in value for character in '\\"\'\r\n'):
            raise ValueError('invalid prepared Doris login metadata')
        values[key] = value
    port = values.get('port', '')
    if (values.keys() != {'host', 'user', 'port'} or not port.isascii() or not port.isdigit()
            or not 1 <= int(port) <= 65535):
        raise ValueError('prepared Doris transport needs the login host, user and port')

    environment = {**os.environ, **{'SIRUI_DORIS_PREPARED_' + key.upper(): value for key, value in values.items()}}

    def launch(argv, **kwargs):
        if argv[:2] != ['mysql', login_option]:
            raise ValueError('prepared Doris transport requires its frozen login group')
        return subprocess.Popen([driver, *argv[1:]], env=environment, **kwargs)

    return launch
