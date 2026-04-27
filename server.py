"""
Enterprise MCP Gateway - HR System
聚合层，将 HR System 的 REST API 包装为 MCP 工具
支持多用户权限控制
"""

import sys
import os

# 添加 lib 目录到 Python 路径
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'lib'))

from mcp.server import FastMCP
from config import HR_SYSTEM_URL, HR_SYSTEM_TOKEN, AUTH_CENTER_URL, AUTH_CENTER_TOKEN, MCP_HOST, MCP_PORT, TOOL_PERMISSIONS
import httpx
from datetime import datetime, timedelta
import time

# 审计日志
from lib.audit import log_audit, query_audit_logs, get_audit_stats

mcp = FastMCP("Enterprise HR MCP Gateway")

# ============ 持久化 HTTP Client（连接池复用）============

_hr_client = None
_auth_client = None

def get_hr_client() -> httpx.AsyncClient:
    """获取 HR System HTTP 客户端（连接池）"""
    global _hr_client
    if _hr_client is None or _hr_client.is_closed:
        _hr_client = httpx.AsyncClient(
            timeout=30.0,
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=50)
        )
    return _hr_client

def get_auth_client() -> httpx.AsyncClient:
    """获取 Auth Center HTTP 客户端（连接池）"""
    global _auth_client
    if _auth_client is None or _auth_client.is_closed:
        _auth_client = httpx.AsyncClient(
            timeout=30.0,
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20)
        )
    return _auth_client


async def validate_auth_center_token(token: str) -> dict | None:
    """验证 Auth Center token，返回用户信息或 None"""
    try:
        client = get_auth_client()
        resp = await client.post(
            f"{AUTH_CENTER_URL}/api/auth/validate",
            json={"token": token},
            headers={"Authorization": f"Bearer {AUTH_CENTER_TOKEN}"} if AUTH_CENTER_TOKEN else {}
        )
        if resp.status_code == 200:
            return resp.json()
        return None
    except Exception as e:
        print(f"Auth Center validation error: {e}")
        return None


async def get_channel_binding(channel_type: str, channel_id: str) -> dict | None:
    """查询飞书用户的 channel binding"""
    try:
        client = get_hr_client()
        resp = await client.get(
            f"{HR_SYSTEM_URL}/api/v1/channel-bindings/by-channel/{channel_type}/{channel_id}",
            headers={"Authorization": f"Bearer {HR_SYSTEM_TOKEN}"} if HR_SYSTEM_TOKEN else {}
        )
        if resp.status_code == 200:
            return resp.json()
        return None
    except Exception:
        return None


def check_tool_permission(tool_name: str, user_permissions: list) -> bool:
    """检查用户是否有权调用该工具"""
    required_perm = TOOL_PERMISSIONS.get(tool_name)
    if not required_perm:
        return True  # 未定义的工具默认放行
    return required_perm in user_permissions or "*" in user_permissions


def require_permission(tool_name: str):
    """权限校验装饰器"""
    async def decorator(func):
        async def wrapper(*args, **kwargs):
            # 从环境变量获取 token（stdio 模式）或从 context 获取（http 模式）
            token = os.getenv("MCP_AUTH_TOKEN", "")

            if token:
                user_ctx = await get_user_context(token)
                if user_ctx:
                    perms = user_ctx.get("permissions", [])
                    if not check_tool_permission(tool_name, perms):
                        raise Exception(f"无权限调用 {tool_name}，需要权限: {TOOL_PERMISSIONS.get(tool_name)}")
            return await func(*args, **kwargs)
        return wrapper
    return decorator


def get_user_info_from_env() -> dict | None:
    """从环境变量获取用户信息（stdio模式）"""
    token = os.getenv("MCP_AUTH_TOKEN", "")
    if not token:
        return None
    # 同步获取缓存的用户信息（stdio模式下用同步方式）
    if token in _user_context_cache_sync:
        return _user_context_cache_sync[token]
    return None


# 同步用户上下文缓存（用于stdio模式）
_user_context_cache_sync = {}


async def call_hr_api(method: str, path: str, params: dict = None, json_data: dict = None, user_info: dict = None) -> dict:
    """调用 HR System API，注入用户信息"""
    url = f"{HR_SYSTEM_URL}{path}"
    headers = {}
    if HR_SYSTEM_TOKEN:
        headers["Authorization"] = f"Bearer {HR_SYSTEM_TOKEN}"

    # 如果有用户信息，注入 company_id 限制（非超级管理员）
    if user_info and user_info.get('role') != 'super_admin':
        if 'company_id' not in params:
            company_id = user_info.get('company_id')
            if company_id:
                params = dict(params) if params else {}
                params['company_id'] = company_id

    client = get_hr_client()
    if method == "GET":
        resp = await client.get(url, params=params, headers=headers)
    elif method == "POST":
        resp = await client.post(url, json=json_data, headers=headers)
    elif method == "PUT":
        resp = await client.put(url, json=json_data, headers=headers)
    elif method == "DELETE":
        resp = await client.delete(url, headers=headers)
    else:
        raise ValueError(f"Unsupported method: {method}")

    if resp.status_code >= 400:
        raise Exception(f"HR API error: {resp.status_code} - {resp.text}")
    return resp.json()


# ============ 工具执行辅助函数（权限校验 + 审计）============

async def execute_tool_with_audit(tool_name: str, func, *args, **kwargs):
    """带权限校验和审计的工具执行"""
    start_time = time.time()
    user_info = kwargs.pop('user_info', None)
    token = os.getenv("MCP_AUTH_TOKEN", "")

    user_id = None
    if token:
        user_ctx = await get_user_context(token)
        if user_ctx:
            user_id = user_ctx.get('user_id')
            perms = user_ctx.get("permissions", [])
            if not check_tool_permission(tool_name, perms):
                error_msg = f"无权限调用 {tool_name}，需要权限: {TOOL_PERMISSIONS.get(tool_name, 'unknown')}"
                log_audit(tool_name, user_id, args, result="denied", error=error_msg)
                raise Exception(error_msg)

    try:
        # 执行原函数
        result = await func(*args, **kwargs, user_info=user_info)
        response_time_ms = int((time.time() - start_time) * 1000)

        # 记录审计日志（成功）
        log_audit(
            tool_name=tool_name,
            user_id=user_id,
            params=str(args)[:500],
            result="success",
            response_time_ms=response_time_ms
        )
        return result
    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        # 记录审计日志（失败）
        log_audit(
            tool_name=tool_name,
            user_id=user_id,
            params=str(args)[:500],
            result="error",
            error=str(e)[:200],
            response_time_ms=response_time_ms
        )
        raise


# ============ 用户上下文管理 ============

_user_context_cache = {}
_user_context_ttl = {}

async def get_user_context(auth_token: str) -> dict | None:
    """
    根据 Auth Center token 获取用户上下文
    缓存 30 秒
    """
    now = datetime.now()
    if auth_token in _user_context_cache and auth_token in _user_context_ttl:
        if now < _user_context_ttl[auth_token]:
            return _user_context_cache[auth_token]

    # 验证 token
    user_info = await validate_auth_center_token(auth_token)
    if not user_info:
        return None

    # 查 channel binding
    # 注意：这里需要从 token 中解析 channel_id，实际需要飞书配合传过来
    # 暂时使用 token 作为缓存 key
    ctx = {
        "user_id": user_info.get("user_id"),
        "username": user_info.get("username"),
        "role": user_info.get("role", "viewer"),
        "permissions": user_info.get("permissions", []),
        "company_id": None,  # 待 channel binding 完善后填充
    }

    _user_context_cache[auth_token] = ctx
    _user_context_ttl[auth_token] = now + timedelta(seconds=30)
    return ctx


# ============ 缓存（保留）============

_cache: dict = {}
_cache_ttl: dict = {}

def get_cached(key: str, ttl_seconds: int = 30) -> dict | None:
    """获取缓存数据"""
    if key in _cache and key in _cache_ttl:
        if datetime.now() < _cache_ttl[key]:
            return _cache[key]
        if key in _cache: del _cache[key]
        if key in _cache_ttl: del _cache_ttl[key]
    return None

def set_cached(key: str, data: dict, ttl_seconds: int = 30):
    """设置缓存数据"""
    _cache[key] = data
    _cache_ttl[key] = datetime.now() + timedelta(seconds=ttl_seconds)

def clear_cache():
    """清空所有缓存"""
    _cache.clear()
    _cache_ttl.clear()


def clear_user_cache():
    """清空用户上下文缓存"""
    global _user_context_cache_sync
    _user_context_cache_sync.clear()
    _user_context_cache.clear()
    _user_context_ttl.clear()


# ============ 工具执行辅助函数（权限校验）============

async def execute_with_permission(tool_name: str, func, *args, **kwargs):
    """带权限校验的工具执行"""
    token = os.getenv("MCP_AUTH_TOKEN", "")
    user_info = None

    if token:
        # 异步获取用户上下文（HTTP模式）
        user_info = await get_user_context(token)
        if user_info:
            perms = user_info.get("permissions", [])
            if not check_tool_permission(tool_name, perms):
                required = TOOL_PERMISSIONS.get(tool_name, "unknown")
                raise Exception(f"无权限调用 {tool_name}，需要权限: {required}")

    # 执行原函数，传入 user_info
    return await func(*args, **kwargs, user_info=user_info)


# ============ 人员管理 Tools ============

@mcp.tool()
async def list_persons(
    skip: int = 0,
    limit: int = 100,
    status: str = None,
    company_id: str = None,
    search: str = None,
    user_info: dict = None
) -> dict:
    """获取人员列表（缓存30秒）"""
    # 权限校验
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_persons", perms):
            raise Exception("无权限调用 list_persons，需要权限: person:read")

    # 数据权限控制：非 super_admin 自动注入 company_id
    effective_company_id = company_id
    if user_info and user_info.get('role') != 'super_admin':
        user_company_id = user_info.get('company_id')
        if user_company_id:
            effective_company_id = user_company_id

    cache_key = f"persons:{skip}:{limit}:{status}:{effective_company_id}:{search}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    params = {"skip": skip, "limit": limit}
    if status:
        params["status"] = status
    if effective_company_id:
        params["company_id"] = effective_company_id
    if search:
        params["search"] = search

    result = await call_hr_api("GET", "/api/v1/persons", params=params)
    set_cached(cache_key, result, ttl_seconds=30)
    return result


@mcp.tool()
async def get_person(person_id: str, user_info: dict = None) -> dict:
    """获取人员详情"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_person", perms):
            raise Exception("无权限调用 get_person，需要权限: person:read")
    return await call_hr_api("GET", f"/api/v1/persons/{person_id}")


@mcp.tool()
async def create_person(data: dict, user_info: dict = None) -> dict:
    """创建人员"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("create_person", perms):
            raise Exception("无权限调用 create_person，需要权限: person:write")
    return await call_hr_api("POST", "/api/v1/persons", json_data=data)


@mcp.tool()
async def update_person(person_id: str, data: dict, user_info: dict = None) -> dict:
    """更新人员"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("update_person", perms):
            raise Exception("无权限调用 update_person，需要权限: person:write")
    return await call_hr_api("PUT", f"/api/v1/persons/{person_id}", json_data=data)


# ============ 派驻管理 Tools ============

@mcp.tool()
async def list_dispatches(
    skip: int = 0,
    limit: int = 100,
    status: str = None,
    person_id: str = None,
    project_id: str = None,
    user_info: dict = None
) -> dict:
    """获取派驻记录列表（缓存30秒）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_dispatches", perms):
            raise Exception("无权限调用 list_dispatches，需要权限: dispatch:read")

    cache_key = f"dispatches:{skip}:{limit}:{status}:{person_id}:{project_id}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    params = {"skip": skip, "limit": limit}
    if status:
        params["status"] = status
    if person_id:
        params["person_id"] = person_id
    if project_id:
        params["project_id"] = project_id

    result = await call_hr_api("GET", "/api/v1/dispatches", params=params)
    set_cached(cache_key, result, ttl_seconds=30)
    return result


@mcp.tool()
async def get_dispatch(dispatch_id: str, user_info: dict = None) -> dict:
    """获取派驻详情"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_dispatch", perms):
            raise Exception("无权限调用 get_dispatch，需要权限: dispatch:read")
    return await call_hr_api("GET", f"/api/v1/dispatches/{dispatch_id}")


@mcp.tool()
async def create_dispatch(data: dict, user_info: dict = None) -> dict:
    """创建派驻记录"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("create_dispatch", perms):
            raise Exception("无权限调用 create_dispatch，需要权限: dispatch:write")
    return await call_hr_api("POST", "/api/v1/dispatches", json_data=data)


@mcp.tool()
async def update_dispatch(dispatch_id: str, data: dict, user_info: dict = None) -> dict:
    """更新派驻记录"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("update_dispatch", perms):
            raise Exception("无权限调用 update_dispatch，需要权限: dispatch:write")
    return await call_hr_api("PUT", f"/api/v1/dispatches/{dispatch_id}", json_data=data)


@mcp.tool()
async def complete_dispatch(dispatch_id: str, user_info: dict = None) -> dict:
    """完成派驻"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("complete_dispatch", perms):
            raise Exception("无权限调用 complete_dispatch，需要权限: dispatch:write")
    return await call_hr_api("POST", f"/api/v1/dispatches/{dispatch_id}/complete")


@mcp.tool()
async def terminate_dispatch(dispatch_id: str, user_info: dict = None) -> dict:
    """终止派驻"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("terminate_dispatch", perms):
            raise Exception("无权限调用 terminate_dispatch，需要权限: dispatch:write")
    return await call_hr_api("POST", f"/api/v1/dispatches/{dispatch_id}/terminate")


# ============ 项目管理 Tools ============

@mcp.tool()
async def list_projects(skip: int = 0, limit: int = 100, status: str = None, user_info: dict = None) -> dict:
    """获取项目列表（缓存30秒）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_projects", perms):
            raise Exception("无权限调用 list_projects，需要权限: project:read")

    cache_key = f"projects:{skip}:{limit}:{status}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    params = {"skip": skip, "limit": limit}
    if status:
        params["status"] = status
    result = await call_hr_api("GET", "/api/v1/projects", params=params)
    set_cached(cache_key, result, ttl_seconds=30)
    return result


@mcp.tool()
async def get_project(project_id: str, user_info: dict = None) -> dict:
    """获取项目详情"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_project", perms):
            raise Exception("无权限调用 get_project，需要权限: project:read")
    return await call_hr_api("GET", f"/api/v1/projects/{project_id}")


# ============ 合同管理 Tools ============

@mcp.tool()
async def list_dispatch_contracts(
    skip: int = 0,
    limit: int = 100,
    status: str = None,
    contract_type: str = None,
    user_info: dict = None
) -> dict:
    """获取派驻合同列表（缓存30秒）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_dispatch_contracts", perms):
            raise Exception("无权限调用 list_dispatch_contracts，需要权限: contract:read")

    cache_key = f"dispatch_contracts:{skip}:{limit}:{status}:{contract_type}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    params = {"skip": skip, "limit": limit}
    if status:
        params["status"] = status
    if contract_type:
        params["contract_type"] = contract_type
    result = await call_hr_api("GET", "/api/v1/dispatch-contracts", params=params)
    set_cached(cache_key, result, ttl_seconds=30)
    return result


@mcp.tool()
async def list_labor_contracts(
    skip: int = 0,
    limit: int = 100,
    status: str = None,
    person_id: str = None,
    user_info: dict = None
) -> dict:
    """获取员工合同列表"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_labor_contracts", perms):
            raise Exception("无权限调用 list_labor_contracts，需要权限: contract:read")

    params = {"skip": skip, "limit": limit}
    if status:
        params["status"] = status
    if person_id:
        params["person_id"] = person_id
    return await call_hr_api("GET", "/api/v1/labor-contracts", params=params)


# ============ 企业管理 Tools ============

@mcp.tool()
async def list_companies(skip: int = 0, limit: int = 100, company_type: str = None, user_info: dict = None) -> dict:
    """获取主体企业列表（缓存30秒）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_companies", perms):
            raise Exception("无权限调用 list_companies，需要权限: company:read")

    cache_key = f"companies:{skip}:{limit}:{company_type}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    params = {"skip": skip, "limit": limit}
    if company_type:
        params["company_type"] = company_type
    result = await call_hr_api("GET", "/api/v1/companies", params=params)
    set_cached(cache_key, result, ttl_seconds=30)
    return result


@mcp.tool()
async def list_dispatch_companies(skip: int = 0, limit: int = 100, user_info: dict = None) -> dict:
    """获取派驻企业列表（缓存30秒）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_dispatch_companies", perms):
            raise Exception("无权限调用 list_dispatch_companies，需要权限: company:read")

    cache_key = f"dispatch_companies:{skip}:{limit}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    result = await call_hr_api("GET", "/api/v1/dispatch-companies", params={"skip": skip, "limit": limit})
    set_cached(cache_key, result, ttl_seconds=30)
    return result


# ============ 证书管理 Tools ============

@mcp.tool()
async def list_certificates(
    skip: int = 0,
    limit: int = 100,
    person_id: str = None,
    certificate_type_id: str = None,
    status: str = None,
    user_info: dict = None
) -> dict:
    """获取证书列表（缓存30秒）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_certificates", perms):
            raise Exception("无权限调用 list_certificates，需要权限: certificate:read")

    cache_key = f"certificates:{skip}:{limit}:{person_id}:{certificate_type_id}:{status}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    params = {"skip": skip, "limit": limit}
    if person_id:
        params["person_id"] = person_id
    if certificate_type_id:
        params["certificate_type_id"] = certificate_type_id
    if status:
        params["status"] = status
    result = await call_hr_api("GET", "/api/v1/certificates", params=params)
    set_cached(cache_key, result, ttl_seconds=30)
    return result


@mcp.tool()
async def get_certificate(certificate_id: str, user_info: dict = None) -> dict:
    """获取证书详情"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_certificate", perms):
            raise Exception("无权限调用 get_certificate，需要权限: certificate:read")
    return await call_hr_api("GET", f"/api/v1/certificates/{certificate_id}")


@mcp.tool()
async def clear_mcp_cache(user_info: dict = None) -> dict:
    """清空MCP缓存（用于数据更新后强制刷新）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("clear_mcp_cache", perms):
            raise Exception("无权限调用 clear_mcp_cache，需要权限: admin")
    clear_cache()
    return {"message": "缓存已清空", "timestamp": datetime.now().isoformat()}


# ============ 考勤管理 Tools ============

@mcp.tool()
async def list_attendance(
    skip: int = 0,
    limit: int = 100,
    person_id: str = None,
    dispatch_id: str = None,
    start_date: str = None,
    end_date: str = None,
    user_info: dict = None
) -> dict:
    """获取考勤记录列表"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_attendance", perms):
            raise Exception("无权限调用 list_attendance，需要权限: attendance:read")

    params = {"skip": skip, "limit": limit}
    if person_id:
        params["person_id"] = person_id
    if dispatch_id:
        params["dispatch_id"] = dispatch_id
    if start_date:
        params["start_date"] = start_date
    if end_date:
        params["end_date"] = end_date
    return await call_hr_api("GET", "/api/v1/attendance", params=params)


# ============ 薪酬管理 Tools ============

@mcp.tool()
async def list_salary_templates(skip: int = 0, limit: int = 100, user_info: dict = None) -> dict:
    """获取薪酬模板列表"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_salary_templates", perms):
            raise Exception("无权限调用 list_salary_templates，需要权限: salary:read")
    return await call_hr_api("GET", "/api/v1/salary/templates", params={"skip": skip, "limit": limit})


# ============ AI 知识库 Tools ============

@mcp.tool()
async def ask_regulation(question: str, user_info: dict = None) -> dict:
    """管理规程AI问答 - 向AI询问管理规程相关问题"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("ask_regulation", perms):
            raise Exception("无权限调用 ask_regulation，需要权限: wiki:read")
    return await call_hr_api("POST", "/api/v1/regulation-chat/ask", json_data={"question": question})


# ============ 仪表盘 Tools ============

@mcp.tool()
async def get_dashboard_stats(user_info: dict = None) -> dict:
    """获取仪表盘统计数据"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_dashboard_stats", perms):
            raise Exception("无权限调用 get_dashboard_stats，需要权限: dashboard:read")
    return await call_hr_api("GET", "/api/v1/dashboard/stats")


# ============ 渠道绑定管理 Tools ============

@mcp.tool()
async def get_channel_binding(channel_type: str, channel_id: str, user_info: dict = None) -> dict:
    """查询渠道绑定（用于飞书用户身份识别）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_channel_binding", perms):
            raise Exception("无权限调用 get_channel_binding，需要权限: admin")

    try:
        client = get_hr_client()
        resp = await client.get(
            f"{HR_SYSTEM_URL}/api/v1/channel-bindings/by-channel/{channel_type}/{channel_id}",
            headers={"Authorization": f"Bearer {HR_SYSTEM_TOKEN}"} if HR_SYSTEM_TOKEN else {}
        )
        if resp.status_code == 200:
            return resp.json()
        elif resp.status_code == 404:
            return {"error": "未找到绑定", "channel_type": channel_type, "channel_id": channel_id}
        else:
            return {"error": f"API错误: {resp.status_code}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def create_channel_binding(channel_type: str, channel_id: str, user_id: str = None, person_id: str = None, company_id: str = None, user_info: dict = None) -> dict:
    """创建渠道绑定（飞书用户首次访问时自动创建）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("create_channel_binding", perms):
            raise Exception("无权限调用 create_channel_binding，需要权限: admin")

    data = {"channel_type": channel_type, "channel_id": channel_id}
    if user_id:
        data["user_id"] = user_id
    if person_id:
        data["person_id"] = person_id
    if company_id:
        data["company_id"] = company_id

    try:
        client = get_hr_client()
        resp = await client.post(
            f"{HR_SYSTEM_URL}/api/v1/channel-bindings",
            json=data,
            headers={"Authorization": f"Bearer {HR_SYSTEM_TOKEN}"} if HR_SYSTEM_TOKEN else {}
        )
        if resp.status_code == 200:
            return resp.json()
        else:
            return {"error": f"API错误: {resp.status_code}", "detail": resp.text}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def list_channel_bindings(skip: int = 0, limit: int = 100, channel_type: str = None, user_info: dict = None) -> dict:
    """查询渠道绑定列表"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_channel_bindings", perms):
            raise Exception("无权限调用 list_channel_bindings，需要权限: admin")

    params = {"skip": skip, "limit": limit}
    if channel_type:
        params["channel_type"] = channel_type

    try:
        client = get_hr_client()
        resp = await client.get(
            f"{HR_SYSTEM_URL}/api/v1/channel-bindings",
            params=params,
            headers={"Authorization": f"Bearer {HR_SYSTEM_TOKEN}"} if HR_SYSTEM_TOKEN else {}
        )
        return resp.json()
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def delete_channel_binding(binding_id: str, user_info: dict = None) -> dict:
    """删除渠道绑定（软删除）"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("delete_channel_binding", perms):
            raise Exception("无权限调用 delete_channel_binding，需要权限: admin")

    try:
        client = get_hr_client()
        resp = await client.delete(
            f"{HR_SYSTEM_URL}/api/v1/channel-bindings/{binding_id}",
            headers={"Authorization": f"Bearer {HR_SYSTEM_TOKEN}"} if HR_SYSTEM_TOKEN else {}
        )
        return resp.json()
    except Exception as e:
        return {"error": str(e)}


# ============ 审计日志 Tools ============

@mcp.tool()
async def get_audit_logs(
    user_id: str = None,
    tool_name: str = None,
    start_date: str = None,
    end_date: str = None,
    limit: int = 100,
    user_info: dict = None
) -> dict:
    """查询审计日志"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_audit_logs", perms):
            raise Exception("无权限调用 get_audit_logs，需要权限: admin")

    logs = query_audit_logs(
        user_id=user_id,
        tool_name=tool_name,
        start_date=start_date,
        end_date=end_date,
        limit=limit
    )
    return {"items": logs, "total": len(logs)}


@mcp.tool()
async def get_audit_statistics(days: int = 7, user_info: dict = None) -> dict:
    """获取审计统计"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_audit_statistics", perms):
            raise Exception("无权限调用 get_audit_statistics，需要权限: admin")

    return get_audit_stats(days=days)


# ============ 审批管理 Tools ============

@mcp.tool()
async def list_approval_definitions(is_active: bool = None, user_info: dict = None) -> dict:
    """查询审批定义列表"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_approval_definitions", perms):
            raise Exception("无权限调用 list_approval_definitions，需要权限: approval:read")

    params = {}
    if is_active is not None:
        params["is_active"] = is_active

    return await call_hr_api("GET", "/api/v1/approvals/definitions", params=params)


@mcp.tool()
async def get_approval_definition(definition_id: str, user_info: dict = None) -> dict:
    """获取单个审批定义"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_approval_definition", perms):
            raise Exception("无权限调用 get_approval_definition，需要权限: approval:read")

    return await call_hr_api("GET", f"/api/v1/approvals/definitions/{definition_id}")


@mcp.tool()
async def list_approval_instances(
    skip: int = 0,
    limit: int = 20,
    status: str = None,
    biz_type: str = None,
    user_info: dict = None
) -> dict:
    """查询审批实例列表"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_approval_instances", perms):
            raise Exception("无权限调用 list_approval_instances，需要权限: approval:read")

    params = {"skip": skip, "limit": limit}
    if status:
        params["status"] = status
    if biz_type:
        params["biz_type"] = biz_type

    return await call_hr_api("GET", "/api/v1/approvals/instances", params=params)


@mcp.tool()
async def get_approval_instance(instance_id: str, user_info: dict = None) -> dict:
    """获取审批实例详情"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("get_approval_instance", perms):
            raise Exception("无权限调用 get_approval_instance，需要权限: approval:read")

    return await call_hr_api("GET", f"/api/v1/approvals/instances/{instance_id}")


@mcp.tool()
async def submit_approval(
    definition_code: str,
    biz_type: str,
    title: str,
    applicant_id: str,
    applicant_name: str,
    biz_id: str = None,
    remarks: str = None,
    user_info: dict = None
) -> dict:
    """提交审批申请"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("submit_approval", perms):
            raise Exception("无权限调用 submit_approval，需要权限: approval:write")

    json_data = {
        "definition_code": definition_code,
        "biz_type": biz_type,
        "biz_id": biz_id,
        "title": title,
        "applicant_id": applicant_id,
        "applicant_name": applicant_name,
        "remarks": remarks
    }
    return await call_hr_api("POST", "/api/v1/approvals/submit", json_data=json_data)


@mcp.tool()
async def approve_approval(instance_id: str, comment: str = None, user_info: dict = None) -> dict:
    """审批通过"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("approve_approval", perms):
            raise Exception("无权限调用 approve_approval，需要权限: approval:write")

    json_data = {
        "instance_id": instance_id,
        "action": "approve",
        "comment": comment
    }
    return await call_hr_api("POST", "/api/v1/approvals/action", json_data=json_data)


@mcp.tool()
async def reject_approval(instance_id: str, comment: str = None, user_info: dict = None) -> dict:
    """审批拒绝"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("reject_approval", perms):
            raise Exception("无权限调用 reject_approval，需要权限: approval:write")

    json_data = {
        "instance_id": instance_id,
        "action": "reject",
        "comment": comment
    }
    return await call_hr_api("POST", "/api/v1/approvals/action", json_data=json_data)


@mcp.tool()
async def list_pending_approvals(approver_id: str, skip: int = 0, limit: int = 20, user_info: dict = None) -> dict:
    """查询待我审批的列表"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_pending_approvals", perms):
            raise Exception("无权限调用 list_pending_approvals，需要权限: approval:read")

    params = {"approver_id": approver_id, "skip": skip, "limit": limit}
    return await call_hr_api("GET", "/api/v1/approvals/pending", params=params)


@mcp.tool()
async def list_my_approvals(applicant_id: str, skip: int = 0, limit: int = 20, user_info: dict = None) -> dict:
    """查询我提交的审批"""
    if user_info:
        perms = user_info.get("permissions", [])
        if not check_tool_permission("list_my_approvals", perms):
            raise Exception("无权限调用 list_my_approvals，需要权限: approval:read")

    params = {"applicant_id": applicant_id, "skip": skip, "limit": limit}
    return await call_hr_api("GET", "/api/v1/approvals/my-submitted", params=params)


# ============ 启动服务器 ============

if __name__ == "__main__":
    import uvicorn

    mode = os.getenv("MCP_MODE", "stdio").lower()

    if mode == "http":
        print(f"🚀 Starting Enterprise HR MCP Gateway (HTTP)...")
        print(f"   HR System: {HR_SYSTEM_URL}")
        print(f"   Auth Center: {AUTH_CENTER_URL}")
        print(f"   MCP Server: {MCP_HOST}:{MCP_PORT}")
        print(f"   Docs: http://localhost:{MCP_PORT}/docs")

        # HTTP 模式需要包装 FastMCP app
        from starlette.middleware.base import BaseHTTPMiddleware
        from starlette.routing import Route
        from starlette.requests import Request
        from starlette.responses import JSONResponse

        async def health_check(request: Request):
            return JSONResponse({"status": "healthy", "service": "enterprise-hr-mcp"})

        class AuthMiddleware(BaseHTTPMiddleware):
            """从 HTTP header 提取用户 token 并验证"""
            async def dispatch(self, request: Request, call_next):
                auth_header = request.headers.get("Authorization", "")
                if auth_header.startswith("Bearer "):
                    token = auth_header[7:]
                    user_ctx = await get_user_context(token)
                    if user_ctx:
                        request.state.user = user_ctx
                response = await call_next(request)
                return response

        mcp_app = mcp.streamable_http_app()

        # 添加健康检查端点
        from starlette.routing import Route
        async def health(request):
            return JSONResponse({"status": "healthy", "service": "enterprise-hr-mcp"})

        # 合并路由
        from starlette.applications import Starlette
        from starlette.middleware import Middleware
        from starlette.middleware.cors import CORSMiddleware

        combined_app = Starlette(
            routes=[
                Route("/health", health),
                Route("/mcp", mcp_app.routes[0].endpoint if mcp_app.routes else health),
            ],
            middleware=[
                Middleware(CORSMiddleware, allow_origins=["*"], allow_headers=["*"]),
                Middleware(AuthMiddleware)
            ]
        )

        uvicorn.run(combined_app, host=MCP_HOST, port=MCP_PORT)
    else:
        print("🚀 Starting Enterprise HR MCP Gateway (stdio)...")
        print(f"   HR System: {HR_SYSTEM_URL}")
        import asyncio
        asyncio.run(mcp.run_stdio_async())