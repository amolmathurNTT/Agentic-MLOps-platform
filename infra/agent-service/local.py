"""Starts the agent service in a container on this machine. Not part of the image, and not needed on AWS.

The emulator's certificate is made for 127.0.0.1, and connectors of a local database name 127.0.0.1 too. In a container
that is the container itself, so these ports are passed on: FORWARD="9297=aws-emulator:9297,5432=postgres:5432".
"""
import asyncio
import os
import runpy
import sys
import threading


async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


def pass_on(host: str, port: int):
    async def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            there = await asyncio.open_connection(host, port)  # looked up each time: it may have been restarted
        except OSError:
            writer.close()
            return
        await asyncio.gather(copy(reader, there[1]), copy(there[0], writer))
    return connected


async def forward(rules: str, ready: threading.Event) -> None:
    for rule in rules.split(","):
        port, target = rule.split("=")
        host, target_port = target.rsplit(":", 1)
        await asyncio.start_server(pass_on(host, int(target_port)), "127.0.0.1", int(port))
    ready.set()
    await asyncio.Event().wait()


ready = threading.Event()
threading.Thread(target=lambda: asyncio.run(forward(os.environ["FORWARD"], ready)), daemon=True).start()
if not ready.wait(10):
    raise SystemExit("could not listen on the ports in FORWARD")
sys.path[0] = os.getcwd()  # as with python -m
runpy.run_module("backend.agent_service", run_name="__main__")
