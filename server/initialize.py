"""One-time bootstrap. Pipe stdout into a private file, never a web log."""

import secrets

from .app import bootstrap, create_app

if __name__ == "__main__":
    login = "fy." + secrets.token_hex(4)
    password = secrets.token_urlsafe(18)
    invite = secrets.token_hex(5).upper()
    secret = bootstrap(create_app(), login, password, invite)
    print("方育素材中心 · 私人管理凭据\n")
    print("登录路径  /fy/")
    print("管理账号  " + login)
    print("初始密码  " + password)
    print("恢复码    " + secret["recovery_code"])
    print("\n请妥善保管。修改密码后请保存新的恢复码。请勿把本文件转发给员工。")
    print("\n员工首次注册可单独告知以下邀请码，可在「我的」内更新。")
    print("邀请码    " + invite)
