from typing import Annotated

from fastapi import Depends, Request

from app.db.connection import Database
from app.services.thresholds import ThresholdConfig
from app.services.uploads import UploadService
from app.services.visibility import VisibilityConfig


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_uploads(request: Request) -> UploadService:
    return request.app.state.uploads


DbDep = Annotated[Database, Depends(get_db)]
UploadsDep = Annotated[UploadService, Depends(get_uploads)]


def get_visibility(request: Request) -> VisibilityConfig:
    return request.app.state.visibility


VisibilityDep = Annotated[VisibilityConfig, Depends(get_visibility)]


def get_thresholds(request: Request) -> ThresholdConfig:
    return request.app.state.thresholds


ThresholdsDep = Annotated[ThresholdConfig, Depends(get_thresholds)]
