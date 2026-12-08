from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# Токен Expo Push: ExponentPushToken[xxxx] (или устаревший ExpoPushToken[xxxx]).
EXPO_TOKEN_PATTERN = r"^Expo(nent)?PushToken\[[A-Za-z0-9_\-]+\]$"


class DeviceRegisterRequest(BaseModel):
    token: str = Field(min_length=20, max_length=255, pattern=EXPO_TOKEN_PATTERN)
    device_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    platform: Literal["ios", "android"]
    app_version: str | None = Field(default=None, max_length=32)


class DeviceResponse(BaseModel):
    device_id: str
    platform: str
