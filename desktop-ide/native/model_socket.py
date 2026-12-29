"""Adapt existing loopback Ollama clients to the launcher's private Unix socket."""
import asyncio

SOCKET = "/socket/local-models.sock"


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    writer.write_eof()


async def forward(client, client_writer):
    remote_writer = None
    try:
        remote, remote_writer = await asyncio.open_unix_connection(SOCKET)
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
    async with await asyncio.start_server(forward, "127.0.0.1", 11434) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
