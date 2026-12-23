"""Dedicated entry point for the standalone teacher test application only."""
from pathlib import Path
import os
import sys


def test_data_dir(home):
    directory = Path(home) / 'Library' / 'Application Support' / 'com.gradedesk.desktop.catest'
    if directory.is_symlink() or (directory / 'GradeDesk').is_symlink():
        raise RuntimeError('测试版数据目录是链接，请改用干净的测试账号。')
    return directory / 'GradeDesk'


if __name__ == '__main__':
    from multiprocessing import freeze_support
    freeze_support()
    directory = test_data_dir(Path.home())
    # register_path() also supplies the print settings path. Scope it to this process.
    os.environ['LOCALAPPDATA'] = str(directory.parent)
    from server.main import main

    # The resolved settings path also determines the account name in Keychain.
    main([*sys.argv[1:], '--data-dir', str(directory)])
