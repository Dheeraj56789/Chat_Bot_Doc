"""Analytics dashboard endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.analytics import AnalyticsDashboardResponse
from app.services.analytics_service import compute_dashboard_analytics

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/dashboard", response_model=AnalyticsDashboardResponse)
def get_dashboard(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AnalyticsDashboardResponse:
    """Return real-time MySQL-backed workspace and document analytics."""
    return compute_dashboard_analytics(db, owner_id=current_user.id)
