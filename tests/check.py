#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Muhammad H. Ali
# SPDX-License-Identifier: MIT
"""Compile this checkout and run its example using an installed Clyth SDK."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DEPENDENCIES = [('sha256@0.1.0', []), ('tlskeys@0.1.0', ['sha256']), ('tlsrecords@0.2.0', []), ('x25519@0.1.0', []), ('x509@0.2.0', ['sha256']), ('tlsclient@0.3.0', ['sha256', 'tlskeys', 'tlsrecords', 'x25519', 'x509'])]
EXAMPLE = 'examples/attach.clyth'
COMMAND_PACKAGE = False
TITLE = 'authenticated 33,200-byte write and 25,001-byte fragmented read'


def checked(*argv, cwd, **kwargs):
    return subprocess.run(list(argv), cwd=cwd, timeout=90, check=True, **kwargs)


def example(args):
    out = args.out.resolve()
    out.mkdir(exist_ok=True, parents=True)
    compiler = str(Path(shutil.which(args.compiler) or args.compiler).absolute())
    manifest = json.loads((ROOT / "package.json").read_bytes())
    name = manifest["name"]
    if DEPENDENCIES:
        if args.sources:
            # Manual source packages work without a package manager or network.
            base = args.sources.resolve()
            packages = {}
            for metadata in base.glob("*/package.json"):
                pkg = json.loads(metadata.read_bytes())
                packages[pkg["name"] + "@" + pkg["version"]] = metadata.parent
        else:
            if args.registry is None:
                raise SystemExit("Supply --registry OFFLINE_MIRROR or --sources SIBLING_CHECKOUTS")
            pm = shutil.which("clythp")
            if pm is None:
                raise SystemExit("Install clythp or supply --sources")
            installed = out / "deps"
            # A registry ZIP cannot carry a lock containing its own content digest.
            # Independent repository checkouts ship release.lock alongside the ZIP.
            lock = ROOT / "release.lock"
            if not lock.is_file():
                lock = out / "release.lock"
                identity = name + "@" + manifest["version"]
                checked(pm, "--registry", args.registry.resolve(), "lock", identity, "-o", lock, cwd=out)
            checked(pm, "--offline", "--registry", args.registry.resolve(), "sync", lock, "--dest", installed, cwd=out)
            packages = {p.name:p for p in (installed / "current").iterdir() if p.is_dir()}
    else:
        packages = {}
    modules = {}
    def bindings(names):
        return [arg for dep in names for arg in ("--module", f"{dep}={modules[dep]}")]
    for full, dependencies in DEPENDENCIES:
        unit = full.split("@")[0]
        if full not in packages:
            raise SystemExit("Missing pinned source dependency " + full)
        modules[unit] = out / (unit + ".cmod")
        checked(compiler, "build-module", packages[full], "--no-packages", "--name", unit, *bindings(dependencies), "-o", modules[unit], cwd=out)
    all_deps = list(modules)
    if not COMMAND_PACKAGE:
        modules[name] = out / (name + ".cmod")
        checked(compiler, "build-module", ROOT, "--no-packages", "--name", name, *bindings(all_deps), "-o", modules[name], cwd=out)
    source = ROOT if COMMAND_PACKAGE else ROOT / EXAMPLE
    exe = out / "application"
    checked(compiler, "build", source, "--no-packages", *bindings(modules), "-o", exe, cwd=out)
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        work = Path(scratch)
        test(exe, work, args)
    if not Path(str(exe) + ".licenses.json").is_file():
        raise SystemExit("Expected application license metadata")
    print(TITLE + " passed")
    print(exe)


from datetime import datetime, timezone
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor

def run(argv, **kw):
    return subprocess.run(argv,check=True,timeout=20,capture_output=True,**kw)


def open_certificates(where):
    where.mkdir(exist_ok=True)
    config=where/"openssl.cnf"
    config.write_text("[req]\ndistinguished_name=dn\n[dn]\n")
    env=os.environ|{"OPENSSL_CONF":str(config)}
    def invoke(*args):run(["openssl",*args],cwd=where,env=env)
    invoke("req","-x509","-newkey","rsa:2048","-nodes","-sha256","-days","2","-subj","/CN=SDK Fixture Root",
        "-addext","basicConstraints=critical,CA:TRUE,pathlen:0","-addext","keyUsage=critical,keyCertSign,cRLSign",
        "-addext","subjectKeyIdentifier=hash","-keyout","root.key","-out","root.pem")
    invoke("req","-new","-newkey","rsa:2048","-nodes","-subj","/CN=fixture","-keyout","leaf.key","-out","leaf.csr")
    (where/"leaf.ext").write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:api.example.test\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n")
    invoke("x509","-req","-in","leaf.csr","-sha256","-days","1","-CA","root.pem","-CAkey","root.key","-set_serial","15","-extfile","leaf.ext","-out","leaf.pem")
    for name in ("root","leaf"):invoke("x509","-in",name+".pem","-outform","DER","-out",name+".der")


def server(conn,ctx):
    with conn,ctx.wrap_socket(conn,server_side=True) as secure:
        want=bytes((i*13+31)%256 for i in range(33200))
        received=bytearray()
        while len(received)<len(want):
            part=secure.recv(2048)
            assert part
            received.extend(part)
        assert bytes(received)==want
        reply=bytes((i*7)%256 for i in range(25001))
        for start,end in ((0,3),(3,16387),(16387,25001)):
            secure.sendall(reply[start:end])
        with secure.unwrap(): pass


def test(exe, work, args):
    open_certificates(work)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ctx.maximum_version=ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(work/"leaf.pem",work/"leaf.key");ctx.num_tickets=0
    utc=datetime.now(timezone.utc).strftime("%Y%m%d%H%M%SZ")
    with socket.socket() as sock, ThreadPoolExecutor(max_workers=1) as pool:
        sock.bind(("127.0.0.1",0));sock.listen(1);sock.settimeout(6)
        def serve():
            stream,_=sock.accept();stream.settimeout(8);server(stream,ctx)
        peer=pool.submit(serve)
        checked(exe,"connect",utc,str(sock.getsockname()[1]),cwd=work)
        peer.result(timeout=8)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default="clythc")
    parser.add_argument("--registry", type=Path, help="extracted official offline source registry")
    parser.add_argument("--sources", type=Path, help="directory of independently checked-out dependency sources")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/check")

    example(parser.parse_args())
