from check import verdict


def test_permissive_licenses_pass() -> None:
    permissive = ["MIT", "Apache-2.0", "BSD-3-Clause", "ISC", "Apache Software License"]
    for expr in permissive:
        assert verdict(expr) is None, expr


def test_copyleft_and_source_available_rejected() -> None:
    for expr in ["AGPL-3.0", "GPL-3.0-only", "LGPL-2.1", "SSPL-1.0", "BUSL-1.1", "RSALv2"]:
        assert verdict(expr) is not None, expr


def test_or_picks_permissive_alternative() -> None:
    assert verdict("(MIT OR GPL-3.0)") is None
    assert verdict("GPL-2.0 OR LGPL-3.0") is not None


def test_unknown_rejected() -> None:
    assert verdict("UNKNOWN") is not None
    assert verdict("") is not None


def test_image_repository_strips_tag_and_digest() -> None:
    from check import image_repository

    assert image_repository("valkey/valkey:8.1") == "valkey/valkey"
    assert image_repository("localhost:5000/gw/portal:1.0") == "localhost:5000/gw/portal"
    assert image_repository("ghcr.io/x/y@sha256:abc") == "ghcr.io/x/y"
    assert image_repository("gateway-portal") == "gateway-portal"


def test_unregistered_or_denied_images_fail() -> None:
    from check import image_packages, verdict

    manifest = """
      containers:
        - image: valkey/valkey:8.1
        - name: x
          image: "minio/minio:latest"
    imageName: ghcr.io/cloudnative-pg/postgresql:17
    """
    found = {p.name: p for p in image_packages(manifest)}
    assert set(found) == {"valkey/valkey", "minio/minio", "ghcr.io/cloudnative-pg/postgresql"}
    assert verdict(found["valkey/valkey"].license) is None
    assert verdict(found["minio/minio"].license) == "许可证未知"


def test_notice_texts_are_deduplicated_and_platform_bindings_skipped() -> None:
    import notices

    texts: dict[str, str] = {}
    first = notices._text_id(texts, "MIT License\n\nCopyright (c) A\n")
    assert first == notices._text_id(texts, "  MIT License\n\nCopyright (c) A")
    assert notices._text_id(texts, "UNKNOWN") is None
    assert notices._text_id(texts, "   ") is None
    assert len(texts) == 1
    assert notices.PLATFORM_BINDING.search("@rolldown/binding-linux-x64-gnu")
    assert notices.PLATFORM_BINDING.search("fsevents")
    assert not notices.PLATFORM_BINDING.search("vue-router")
