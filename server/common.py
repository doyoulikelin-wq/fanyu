from flask import g, request


class Problem(Exception):
    def __init__(self, message, status=400):
        self.message, self.status = message, status
        super().__init__(message)


def require(condition, message, status=400):
    if not condition:
        raise Problem(message, status)


def data():
    obj = request.get_json(silent=True)
    require(isinstance(obj, dict), "请提交有效的内容")
    return obj


def field(obj, name, limit, required=False):
    value = obj.get(name, "")
    require(isinstance(value, str) and "\x00" not in value, "内容格式不正确")
    value = value.strip()
    require(not required or value, "请填写必填项")
    require(len(value) <= limit, f"内容过长，最多 {limit} 字")
    return value


def page_args():
    page = request.args.get("page", 1, type=int)
    limit = request.args.get("limit", 30, type=int)
    require(1 <= limit <= 100 and 1 <= page <= 10000000, "分页参数有误")
    return page, limit


def admin():
    require(g.user["role"] == "admin", "无权访问", 403)


def web_only():
    require(not g.get("token_id"), "需在网页中操作", 403)
