"""Workflow principals are derived from authenticated transport, never request input."""


def can_access(job, *, principal, actor, brands=None, legacy_brand=None):
    if job is None or not actor:
        return False
    if principal == "admin":
        return True
    params = job.get("params", {})
    module_owner = params.get("module_owner")
    if principal == "module":
        return module_owner == actor
    if module_owner:
        return False
    if principal == "telegram":
        return bool(params.get("brand_id") and params.get("telegram_chat_id") == actor)
    if principal == "moderator":
        if job.get("execution_mode") == "legacy":
            return legacy_brand in (brands or ())
        return params.get("brand_id") in (brands or ()) and job.get("owner") == actor
    return False
