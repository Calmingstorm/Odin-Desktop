"""Owner-authenticated Unix transport, independent of core method policy.

Core serializes subscribe response + replay + setting subscribed and publish with
its journal lock. A dispatcher returning None has already sent its own response.
Most requests run sequentially per connection. Prompts and skill installs
must not prevent that same connection from issuing other commands.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import ipc_auth
from .authority import OwnerAuthority, OwnerContext
from .platform import current_platform
from .platform.variants import windows_variant
from .protocol import (
    HANDSHAKE_TIMEOUT,
    MAX_FRAME,
    PROTOCOL_MAJOR,
    PROTOCOL_MINOR,
    ProtocolError,
    encode_frame,
    read_frame,
    validate_hello,
    validate_max_frame,
    validate_request,
)

# These journalled effects never edit core settings or publish settings events.
CONCURRENT_EFFECTS = frozenset({
    "skills.save", "integrations.email.test", "webhooks.outbound.test",
    "knowledge.import", "knowledge.ingest", "knowledge.reingest", "knowledge.delete",
    "knowledge.restore", "knowledge.merge",
})
_JOURNALLED_REQUESTS = CONCURRENT_EFFECTS | {"providers.ollama.set"}
_CONCURRENT_REQUESTS = _JOURNALLED_REQUESTS | {"secrets.unlock", "models.discover"}

_BYE_REASONS = {"unauthorized", "incompatible", "wrong_profile", "protocol_error",
                "shutdown", "parent_lost", "internal_error"}


class Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 owner: OwnerContext, max_frame: int = MAX_FRAME):
        self.reader = reader
        self.writer = writer
        self.owner_context = owner
        self.owner = owner
        self.max_frame = max_frame
        self.subscribed = False
        self.event_seq = 0
        self._send_lock = asyncio.Lock()

    async def send(self, message: dict) -> None:
        frame = encode_frame(message, self.max_frame)
        async with self._send_lock:
            self.writer.write(frame)
            await asyncio.wait_for(self.writer.drain(), HANDSHAKE_TIMEOUT)


class IpcServer:
    def __init__(self, socket_path: Path | str, token_file: Path | str, profile_id: str,
                 authority: OwnerAuthority, welcome: Callable[[], dict],
                 dispatch: Callable[[Connection, dict], Awaitable[dict | None]],
                 *, max_frame: int = MAX_FRAME):
        if authority.profile_id != profile_id:
            raise ValueError("IPC authority profile mismatch")
        self.socket_path = Path(socket_path)
        self.token_file = Path(token_file)
        self.profile_id = profile_id
        self.authority = authority
        self.welcome = welcome
        self.dispatch = dispatch
        self.max_frame = validate_max_frame(max_frame)
        self.connections: set[Connection] = set()
        self._tasks: set[asyncio.Task] = set()
        self._skill_saves: set[asyncio.Task] = set()
        self._active_effects: dict[str, asyncio.Event] = {}
        self._writers: set[asyncio.StreamWriter] = set()
        self._server = None
        self._ipc = current_platform().ipc
        self.endpoint = self._ipc.endpoint(self.socket_path)
        self._token = None
        self._closing = False

    @windows_variant("src.desktop.platform.windows_ipc:ipc_server_start")
    async def start(self) -> None:
        if self._server is not None or self._closing:
            raise RuntimeError("IPC server already started or closed")
        self._token = self._ipc.load_token(self.token_file)
        try:
            self._server = await self.endpoint.listen(self._accept)
        except BaseException:
            self._token = None
            raise

    def _accept(self, reader, writer):
        if self._closing:
            writer.close()
            return
        self._writers.add(writer)
        task = asyncio.create_task(self._serve(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _bye(self, writer, reason):
        reason = reason if reason in _BYE_REASONS else "shutdown"
        try:
            writer.write(encode_frame({"t": "bye", "reason": reason}, self.max_frame))
            await asyncio.wait_for(writer.drain(), HANDSHAKE_TIMEOUT)
        except (OSError, TimeoutError, ProtocolError):
            pass

    async def _serve(self, reader, writer):
        connection = None
        connection_tasks = set()
        try:
            uid = self._ipc.peer(writer)
            if uid != self._ipc.owner:
                await self._bye(writer, "unauthorized")
                return
            hello = await asyncio.wait_for(read_frame(reader, self.max_frame), HANDSHAKE_TIMEOUT)
            validate_hello(hello)
            if not ipc_auth.token_matches(self._token, hello["token"]):
                await self._bye(writer, "unauthorized")
                return
            if hello["protocol"]["major"] != PROTOCOL_MAJOR:
                await self._bye(writer, "incompatible")
                return
            if hello["profile_id"] != self.profile_id:
                await self._bye(writer, "wrong_profile")
                return
            owner = self.authority.authenticate_local(peer_uid=uid)
            connection = Connection(reader, writer, owner, self.max_frame)
            welcome = dict(self.welcome())
            welcome.update(t="welcome", protocol={"major": PROTOCOL_MAJOR, "minor": PROTOCOL_MINOR},
                           profile_id=self.profile_id, max_frame=self.max_frame)
            await connection.send(welcome)
            self.connections.add(connection)
            while not self._closing:
                message = await read_frame(reader, self.max_frame)
                if not self.authority.accepts(owner):
                    await self._bye(writer, "unauthorized")
                    return
                if self._closing:
                    return
                if message.get("t") == "ping" and "n" in message:
                    await connection.send({"t": "pong", "n": message["n"]})
                elif message.get("t") == "req":
                    validate_request(message)
                    if message["method"] in _CONCURRENT_REQUESTS:
                        # A journalled effect belongs to the server, not its socket.
                        # Finish its receipt on disconnect; shutdown still cancels
                        # network work, but waits for a skill installation to settle.
                        task = asyncio.create_task(self._concurrent_request(connection, message))
                        self._tasks.add(task)
                        task.add_done_callback(self._tasks.discard)
                        if message["method"] == "skills.save":
                            self._skill_saves.add(task)
                            task.add_done_callback(self._skill_saves.discard)
                        elif message["method"] not in _JOURNALLED_REQUESTS:
                            connection_tasks.add(task)
                            task.add_done_callback(connection_tasks.discard)
                        await asyncio.sleep(0)
                        continue
                    response = await self.dispatch(connection, message)
                    if response is not None:
                        await connection.send(response)
                else:
                    raise ProtocolError("unknown message type")
        except (ProtocolError, TimeoutError):
            await self._bye(writer, "protocol_error")
        except PermissionError:
            await self._bye(writer, "unauthorized")
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        except Exception:
            # Never log exception text: callback/payload errors may contain credentials.
            await self._bye(writer, "internal_error")
        finally:
            for task in tuple(connection_tasks):
                task.cancel()
            await asyncio.gather(*connection_tasks, return_exceptions=True)
            if connection is not None:
                self.connections.discard(connection)
            self._writers.discard(writer)
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), HANDSHAKE_TIMEOUT)
            except (OSError, TimeoutError):
                pass

    async def _concurrent_request(self, connection, message):
        try:
            ident = message["id"]
            active = self._active_effects.get(ident)
            if active is not None:
                # A reconnect can replay an ID before the first socket's command
                # commits. Wait for that receipt, then recheck its exact binding
                # through normal dispatch. Never cache parameters or responses.
                await active.wait()
            leader = active is None and message["method"] in _JOURNALLED_REQUESTS
            if leader:
                self._active_effects[ident] = asyncio.Event()
            try:
                response = await self.dispatch(connection, message)
            finally:
                if leader:
                    self._active_effects.pop(ident).set()
            if not self.authority.accepts(connection.owner_context):
                raise PermissionError
            if response is not None:
                await connection.send(response)
        except (ConnectionError, OSError, PermissionError):
            connection.writer.close()
        except Exception:
            # Detached dispatch must not leak an unobserved secret-bearing
            # traceback; match the ordinary serving path's scrubbed refusal.
            await self._bye(connection.writer, "internal_error")
            connection.writer.close()

    async def publish(self, event: dict) -> None:
        """Call under core's subscription/replay serialization, after journal append."""
        async def deliver(connection):
            if not self.authority.accepts(connection.owner_context):
                await self._bye(connection.writer, "unauthorized")
                connection.writer.close()
                return
            if connection.subscribed and event["seq"] > connection.event_seq:
                try:
                    await connection.send(event)
                    connection.event_seq = event["seq"]
                except (OSError, TimeoutError):
                    connection.writer.close()
        await asyncio.gather(*(deliver(connection) for connection in tuple(self.connections)))

    async def close_listener(self) -> None:
        """Stop admission without disconnecting subscribers before quiesce publication."""
        self._closing = True
        if self._server is not None:
            self._server.close()
            # Python 3.12 wait_closed also waits for accepted transports. Keep
            # them alive here so core can publish quiescing before disconnect.

    async def shutdown(self, reason: str = "shutdown") -> None:
        await self.close_listener()
        # Core has signalled the package workers to stop. Give admitted saves
        # their final receipt before bye; no producer may touch a closed store.
        await asyncio.gather(*self._skill_saves, return_exceptions=True)
        await asyncio.gather(*(self._bye(c.writer, reason) for c in tuple(self.connections)))
        for writer in tuple(self._writers):
            writer.close()
        current = asyncio.current_task()
        tasks = [task for task in self._tasks if task is not current]
        for task in tasks:
            if task not in self._skill_saves:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), HANDSHAKE_TIMEOUT)
            finally:
                self._server = None
                self._cleanup_socket()
        else:
            self._cleanup_socket()

    def _cleanup_socket(self) -> None:
        try:
            self.endpoint.close()
        finally:
            self._token = None
