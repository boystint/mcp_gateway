import os
from dotenv import load_dotenv

load_dotenv()

# HR System API
HR_SYSTEM_URL = os.getenv("HR_SYSTEM_URL", "http://localhost:8001")
HR_SYSTEM_TOKEN = os.getenv("HR_SYSTEM_TOKEN", "")  # JWT token for auth

# Auth Center API
AUTH_CENTER_URL = os.getenv("AUTH_CENTER_URL", "http://localhost:8002")
AUTH_CENTER_TOKEN = os.getenv("AUTH_CENTER_TOKEN", "")  # 系统内部调用Auth Center的token

# MCP Server
MCP_HOST = os.getenv("MCP_HOST", "0.0.0.0")
MCP_PORT = int(os.getenv("MCP_PORT", "8090"))

# ============ 工具权限映射 ============
TOOL_PERMISSIONS = {
    # 人员管理
    "list_persons": "person:read",
    "get_person": "person:read",
    "create_person": "person:write",
    "update_person": "person:write",
    "delete_person": "person:delete",

    # 派驻管理
    "list_dispatches": "dispatch:read",
    "get_dispatch": "dispatch:read",
    "create_dispatch": "dispatch:write",
    "update_dispatch": "dispatch:write",
    "complete_dispatch": "dispatch:write",
    "terminate_dispatch": "dispatch:write",

    # 项目管理
    "list_projects": "project:read",
    "get_project": "project:read",

    # 合同管理
    "list_dispatch_contracts": "contract:read",
    "list_labor_contracts": "contract:read",

    # 企业管理
    "list_companies": "company:read",
    "list_dispatch_companies": "company:read",

    # 证书管理
    "list_certificates": "certificate:read",
    "get_certificate": "certificate:read",

    # 考勤管理
    "list_attendance": "attendance:read",

    # 薪酬管理
    "list_salary_templates": "salary:read",

    # AI知识库
    "ask_regulation": "wiki:read",

    # 仪表盘
    "get_dashboard_stats": "dashboard:read",

    # 渠道绑定管理
    "get_channel_binding": "admin",
    "create_channel_binding": "admin",
    "list_channel_bindings": "admin",
    "delete_channel_binding": "admin",

    # 审计日志
    "get_audit_logs": "admin",
    "get_audit_statistics": "admin",

    # 审批管理
    "list_approval_definitions": "approval:read",
    "get_approval_definition": "approval:read",
    "list_approval_instances": "approval:read",
    "get_approval_instance": "approval:read",
    "submit_approval": "approval:write",
    "approve_approval": "approval:write",
    "reject_approval": "approval:write",
    "list_pending_approvals": "approval:read",
    "list_my_approvals": "approval:read",
}