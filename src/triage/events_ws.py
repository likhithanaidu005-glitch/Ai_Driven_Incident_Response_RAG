"""
WebSocket Event Manager for Live Dashboard Streaming.
Broadcasts real-time incident lifecycle events to connected UI clients.
"""

import asyncio
from typing import List, Optional
from fastapi import WebSocket


class EventWebSocketManager:
    """Manages active WebSocket connections and broadcasts incident stage events safely across threads."""

    def __init__(self):
        self.active_connections: List[WebSocket] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_loop(self, loop: asyncio.AbstractEventLoop):
        """Register the main FastAPI asyncio loop for thread-safe broadcasts."""
        self._loop = loop

    async def connect(self, websocket: WebSocket):
        if self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                pass
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        to_remove = []
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                to_remove.append(connection)

        for conn in to_remove:
            self.disconnect(conn)

    def broadcast_sync(self, message: dict):
        """Broadcast an event safely from synchronous or background polling threads."""
        if not self.active_connections:
            return
        try:
            running_loop = asyncio.get_running_loop()
            if self._loop is None or running_loop == self._loop:
                running_loop.create_task(self.broadcast(message))
                return
        except RuntimeError:
            pass

        if self._loop and self._loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self.broadcast(message), self._loop)
            try:
                future.result(timeout=2)
            except Exception as e:
                print(f"[!] Thread-safe WebSocket broadcast warning: {e}", flush=True)

    async def broadcast_event(self, event_type: str, incident_id: str, stage: str, step_index: int, payload: dict):
        event_message = {
            "event_type": event_type,
            "incident_id": incident_id,
            "stage": stage,
            "step_index": step_index,
            "payload": payload,
        }
        await self.broadcast(event_message)


ws_manager = EventWebSocketManager()
