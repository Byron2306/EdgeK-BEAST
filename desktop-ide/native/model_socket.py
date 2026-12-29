"""Adapt existing loopback Ollama clients to the launcher's private Unix socket."""
import asyncio
from functools import partial
from pathlib import Path

SOCKET = "/socket/local-models.sock"


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    writer.write_eof()


async def forward(socket, client, client_writer):
    remote_writer = None
    try:
        remote, remote_writer = await asyncio.open_unix_connection(socket)
        async with asyncio.TaskGroup() as group:
            group.create_task(copy(client, remote_writer))
            group.create_task(copy(remote, client_writer))
    except (OSError, ExceptionGroup):
        pass
    finally:
        client_writer.close()
        if remote_writer:
            remote_writer.close()


async def main():
    endpoints = {11434: SOCKET, 8101: "/socket/gateway.sock"}
    if Path("/socket/nvidia-chat.sock").is_socket():
        endpoints[11435] = "/socket/nvidia-chat.sock"
    for port in (8111, 8112, 8113):
        socket = f"/socket/commons-{port}.sock"
        if Path(socket).is_socket():
            endpoints[port] = socket
    async with asyncio.TaskGroup() as group:
        for port, socket in endpoints.items():
            server = await asyncio.start_server(partial(forward, socket), "127.0.0.1", port)
            group.create_task(server.serve_forever())


if __name__ == "__main__":
    asyncio.run(main())
