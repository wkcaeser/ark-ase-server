"""Deploy an ARK: Survival Evolved Workshop download to Content/Mods."""

import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import struct
import tempfile
import zlib


def read_exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("truncated Workshop file")
    return data


def extract_asset(source, target):
    with source.open("rb") as data, target.open("wb") as output:
        magic, chunk_size, compressed_total, raw_total = struct.unpack(
            "<QQQQ", read_exact(data, 32)
        )
        if magic != 0x9E2A83C1 or not 1 <= chunk_size <= 16 * 1024 * 1024:
            raise ValueError(f"invalid compressed asset: {source}")
        chunks = [
            struct.unpack("<QQ", read_exact(data, 16))
            for _ in range((raw_total + chunk_size - 1) // chunk_size)
        ]
        if sum(size for size, _ in chunks) != compressed_total:
            raise ValueError(f"invalid compressed size: {source}")
        if sum(size for _, size in chunks) != raw_total:
            raise ValueError(f"invalid raw size: {source}")
        for compressed_size, raw_size in chunks:
            raw = zlib.decompress(read_exact(data, compressed_size))
            if len(raw) != raw_size:
                raise ValueError(f"invalid chunk size: {source}")
            output.write(raw)
        if data.read(1):
            raise ValueError(f"unexpected trailing data: {source}")


def read_string(stream):
    size, = struct.unpack("<I", read_exact(stream, 4))
    value = read_exact(stream, size)
    if not value.endswith(b"\0"):
        raise ValueError("invalid string in mod.info")
    return struct.pack("<I", size) + value


def descriptor(source, mod_id):
    with (source / "mod.info").open("rb") as info:
        name = read_string(info)
        count, = struct.unpack("<I", read_exact(info, 4))
        maps = [read_string(info) for _ in range(count)]
    metadata = source / "modmeta.info"
    properties = (
        metadata.read_bytes() if metadata.is_file()
        else b"\x01\0\0\0\x08\0\0\0ModType\0\x02\0\0\0" + b"1\0"
    )
    path = f"../../../ShooterGame/Content/Mods/{mod_id}\0".encode()
    return (
        struct.pack("<Q", mod_id) + name + struct.pack("<I", len(path)) + path
        + struct.pack("<I", count) + b"".join(maps)
        + bytes.fromhex("33 ff 22 ff 02 00 00 00 01") + properties
    )


def asset_path(path):
    if path.suffix == ".z":
        return path.with_suffix("")
    return path


def copy_asset(source, target, mode):
    if source.suffix == ".z":
        extract_asset(source, target)
    elif mode == "symlink" and source.name not in {"mod.info", "modmeta.info"}:
        target.symlink_to(source)
    elif mode == "auto":
        try:
            os.link(source, target)
        except OSError:
            shutil.copy2(source, target)
    else:
        shutil.copy2(source, target)


def deploy(workshop, destination, mod_id, mode):
    source = next(
        (
            path for path in (workshop / "WindowsNoEditor", workshop / "LinuxNoEditor", workshop)
            if (path / "mod.info").is_file()
        ),
        None,
    )
    if source is None:
        raise ValueError(f"missing Workshop mod.info: {workshop}")
    mod_dir = destination / str(mod_id)
    mod_file = mod_dir.with_suffix(".mod")
    mod_descriptor = descriptor(source, mod_id)
    assets = [
        path for path in sorted(source.rglob("*"))
        if path.is_file() and not path.name.endswith(".z.uncompressed_size")
    ]
    if not any(path.name.endswith((".uasset", ".umap", ".uasset.z", ".umap.z")) for path in assets):
        raise ValueError(f"no cooked assets: {source}")
    targets = [asset_path(path.relative_to(source)) for path in assets]
    if len(set(targets)) != len(targets):
        raise ValueError(f"multiple Workshop files deploy to the same path: {source}")
    signature = hashlib.sha256(mode.encode() + mod_descriptor)
    for path in assets:
        stat = path.stat()
        signature.update(os.fsencode(path.relative_to(source)) + b"\0")
        signature.update(struct.pack("<QQ", stat.st_size, stat.st_mtime_ns))
    marker = signature.hexdigest()
    marker_file = mod_dir / ".workshop-deployment"
    if mod_file.is_file() and mod_file.read_bytes() == mod_descriptor:
        if (
            marker_file.is_file()
            and marker_file.read_text() == marker
            and all((mod_dir / path).is_file() for path in targets)
        ):
            return "already deployed"

    with tempfile.TemporaryDirectory(prefix=f".installing-{mod_id}-", dir=destination) as temp:
        stage = Path(temp) / "new"
        stage.mkdir()
        for path, relative_target in zip(assets, targets):
            target = stage / relative_target
            target.parent.mkdir(parents=True, exist_ok=True)
            copy_asset(path, target, mode)
        (stage / marker_file.name).write_text(marker)
        new_descriptor = Path(temp) / mod_file.name
        new_descriptor.write_bytes(mod_descriptor)
        previous = Path(temp) / "previous"
        if mod_dir.exists() or mod_dir.is_symlink():
            mod_dir.rename(previous)
        try:
            stage.rename(mod_dir)
            new_descriptor.replace(mod_file)
        except OSError:
            if mod_dir.exists():
                mod_dir.rename(stage)
            if previous.exists() or previous.is_symlink():
                previous.rename(mod_dir)
            raise
    return "deployed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workshop", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("mod_id", type=int)
    parser.add_argument("mode", choices=("auto", "copy", "symlink"))
    args = parser.parse_args()
    directory = os.open(args.destination, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        print(deploy(args.workshop.resolve(), args.destination, args.mod_id, args.mode))
    except (OSError, ValueError, struct.error, zlib.error) as error:
        parser.exit(1, f"Workshop mod {args.mod_id}: {error}\n")
    finally:
        os.close(directory)


if __name__ == "__main__":
    main()
