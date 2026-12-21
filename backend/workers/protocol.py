"""Binary v1 worker pipes. The same framing runs in both processes."""

from typing import IO

from google.protobuf.message import DecodeError, Message

MAJOR = 1
MAX_BYTES = 65536


def send(stream: IO[bytes], message: Message) -> None:
    data = message.SerializeToString()
    if not 0 < len(data) <= MAX_BYTES:
        raise RuntimeError("Invalid worker frame size")
    stream.write(len(data).to_bytes(4, "little") + data)
    stream.flush()


def receive[T: Message](stream: IO[bytes], message: T) -> T:
    header = stream.read(4)
    size = int.from_bytes(header, "little")
    if len(header) != 4 or not 0 < size <= MAX_BYTES:
        raise RuntimeError("Missing or invalid worker frame")
    data = stream.read(size)
    if len(data) != size:
        raise RuntimeError("Truncated worker frame")
    try:
        message.ParseFromString(data)
    except DecodeError as exc:
        raise RuntimeError("Invalid worker message") from exc
    return message
