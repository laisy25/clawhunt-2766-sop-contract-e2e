"""演示/联调种子数据：1 家会员企业 + 1 位会员经理 + 已发布的「新会员入会」SOP（7 步 / 3 个工作日）。

全部为虚构数据，ID 固定，便于样例事件 JSON 直接复跑。
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import new_id, utcnow
from app.models import Company, SopStep, SopTemplate, Staff

DEMO_ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
DEMO_SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
DEMO_COMPANY_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
DEMO_MANAGER_ID = uuid.UUID("44444444-4444-4444-8444-444444444444")
DEMO_TEMPLATE_ID = uuid.UUID("55555555-5555-4555-8555-555555555555")
DEMO_CONTRACT_ID = uuid.UUID("66666666-6666-4666-8666-666666666666")

TEMPLATE_CODE = "NEW_MEMBER_ONBOARDING"
TEMPLATE_NAME = "新会员入会"
STEPS = (
    "核对入会资料",
    "建立会员档案",
    "分配会员权益",
    "开通空间门禁",
    "安排首次拜访",
    "录入需求画像",
    "发送入会确认",
)


def seed(session: Session, org_id: uuid.UUID = DEMO_ORG_ID, site_id: uuid.UUID = DEMO_SITE_ID) -> dict:
    manager = session.execute(
        select(Staff).where(Staff.org_id == org_id, Staff.employee_no == "E1001")
    ).scalar_one_or_none()
    if manager is None:
        manager = Staff(
            id=DEMO_MANAGER_ID if org_id == DEMO_ORG_ID else new_id(),
            org_id=org_id,
            site_id=site_id,
            created_by="demo.seed",
            name="陈嘉禾（虚构）",
            employee_no="E1001",
            role_code="member_manager",
            wecom_userid="wx_mm_1001",
            status="active",
        )
        session.add(manager)
        session.flush()

    company = session.execute(
        select(Company).where(Company.org_id == org_id, Company.code == "C0001")
    ).scalar_one_or_none()
    if company is None:
        company = Company(
            id=DEMO_COMPANY_ID if org_id == DEMO_ORG_ID else new_id(),
            org_id=org_id,
            site_id=site_id,
            created_by="demo.seed",
            code="C0001",
            name="星桥科技（虚构）",
            member_manager_id=manager.id,
            status="active",
        )
        session.add(company)
        session.flush()

    template = session.execute(
        select(SopTemplate).where(
            SopTemplate.org_id == org_id, SopTemplate.code == TEMPLATE_CODE, SopTemplate.version == 1
        )
    ).scalar_one_or_none()
    if template is None:
        template = SopTemplate(
            id=DEMO_TEMPLATE_ID if org_id == DEMO_ORG_ID else new_id(),
            org_id=org_id,
            site_id=site_id,
            created_by="demo.seed",
            code=TEMPLATE_CODE,
            name=TEMPLATE_NAME,
            version=1,
            status="published",
            owner_role_code="member_manager",
            business_days=3,
            published_at=utcnow(),
        )
        session.add(template)
        session.flush()
        for seq, name in enumerate(STEPS, start=1):
            session.add(
                SopStep(
                    id=new_id(),
                    org_id=org_id,
                    site_id=site_id,
                    created_by="demo.seed",
                    template_id=template.id,
                    seq=seq,
                    name=name,
                    role_code="member_manager",
                )
            )

    draft_v2 = session.execute(
        select(SopTemplate).where(
            SopTemplate.org_id == org_id, SopTemplate.code == TEMPLATE_CODE, SopTemplate.version == 2
        )
    ).scalar_one_or_none()
    if draft_v2 is None:
        draft_v2 = SopTemplate(
            id=new_id(),
            org_id=org_id,
            site_id=site_id,
            created_by="demo.seed",
            code=TEMPLATE_CODE,
            name=f"{TEMPLATE_NAME}（改版草稿）",
            version=2,
            status="draft",
            owner_role_code="member_manager",
            business_days=5,
            published_at=None,
        )
        session.add(draft_v2)
        session.flush()
        for seq, name in enumerate(STEPS, start=1):
            session.add(
                SopStep(
                    id=new_id(),
                    org_id=org_id,
                    site_id=site_id,
                    created_by="demo.seed",
                    template_id=draft_v2.id,
                    seq=seq,
                    name=f"{name}（v2 草稿）",
                    role_code="member_manager",
                )
            )

    session.commit()
    return {
        "org_id": str(org_id),
        "site_id": str(site_id),
        "company_id": str(company.id),
        "member_manager_id": str(manager.id),
        "template_id": str(template.id),
        "template_code": TEMPLATE_CODE,
        "template_version": template.version,
        "business_days": template.business_days,
        "step_count": len(STEPS),
    }
