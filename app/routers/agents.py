"""Server-side display labels for agent addresses."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import AGENT_LABEL_MAX_LENGTH, AgentLabel
from app.schemas import AgentLabelOut, AgentLabelRequest

router = APIRouter(prefix="/agents", tags=["agents"])


@router.put(
    "/{agent}/label",
    response_model=AgentLabelOut,
    summary="Set an agent display label",
)
async def set_agent_label(
    payload: AgentLabelRequest,
    agent: str = Path(min_length=1, max_length=AGENT_LABEL_MAX_LENGTH, description="Agent Stellar address."),
    db: AsyncSession = Depends(get_db),
) -> AgentLabelOut:
    label = await db.get(AgentLabel, agent)
    if label is None:
        label = AgentLabel(agent=agent, label=payload.label)
        db.add(label)
    else:
        label.label = payload.label
    await db.commit()
    return AgentLabelOut(agent=label.agent, label=label.label)


@router.delete(
    "/{agent}/label",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove an agent display label",
)
async def delete_agent_label(
    agent: str = Path(min_length=1, max_length=AGENT_LABEL_MAX_LENGTH, description="Agent Stellar address."),
    db: AsyncSession = Depends(get_db),
) -> Response:
    label = await db.get(AgentLabel, agent)
    if label is None:
        raise HTTPException(status_code=404, detail="Agent label not found")
    await db.delete(label)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
