"""Email normalisation and validation, and NUL-free text."""

import pytest
from fastapi import APIRouter, FastAPI
from httpx import Response
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.core.json_body import DecimalJSONRoute
from app.shared.emails import EmailAddress, InvalidEmailError, normalize_email, validate_email
from app.shared.text import SafeText
from tests.conftest import ClientFactory

LONGEST_DOMAIN = ".".join(["b" * 63, "c" * 63, "d" * 61])  # 189 characters


@pytest.mark.parametrize(
    "email",
    [
        "owner@example.com",
        "first.last+tag@sub.example.co.in",
        "a!#$%&'*+/=?^_`{|}~-z@example.com",
        "a@b.c",
        "a" * 64 + "@" + LONGEST_DOMAIN,  # exactly 254 characters
    ],
)
def test_valid_addresses(email: str) -> None:
    assert validate_email(email) == email


def test_addresses_are_trimmed_and_lower_cased() -> None:
    assert validate_email("  Owner@Example.COM \n") == "owner@example.com"
    assert normalize_email("  Owner@Example.COM ") == "owner@example.com"
    assert TypeAdapter(EmailAddress).validate_python(" A@B.Co ") == "a@b.co"


@pytest.mark.parametrize(
    "email",
    [
        "",
        "   ",
        "plainaddress",
        "@example.com",
        "user@",
        "a@@example.com",
        "a@b@example.com",
        ".a@example.com",
        "a.@example.com",
        "a..b@example.com",
        "a b@example.com",
        "a\tb@example.com",
        "a\x00@example.com",
        "a@exa\nmple.com",
        "a(b)@example.com",
        "a@localhost",
        "a@-example.com",
        "a@example-.com",
        "a@example..com",
        "a@example.com.",
        "a@exa_mple.com",
        "a@" + "b" * 64 + ".com",
        "a" * 65 + "@example.com",
        "a" * 64 + "@" + LONGEST_DOMAIN + "d",  # 255 characters
        "jos\u00e9@example.com",
        "a@b\u00fccher.de",
        "\u212a@example.com",  # KELVIN SIGN lower-cases to an ASCII "k"
    ],
)
def test_invalid_addresses(email: str) -> None:
    with pytest.raises(InvalidEmailError):
        validate_email(email)
    with pytest.raises(ValidationError):
        TypeAdapter(EmailAddress).validate_python(email)


@pytest.mark.parametrize(
    "value",
    [
        "Basmati rice ₹ 1kg\n",
        "दूध 1 लीटर, 牛奶, молоко, حليب",  # Hindi, Chinese, Russian, Arabic
        "Milk 🥛 and 🇮🇳",  # characters outside the Basic Multilingual Plane
        "",
    ],
)
def test_safe_text_accepts_valid_unicode(value: str) -> None:
    assert TypeAdapter(SafeText).validate_python(value) == value


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("\x00", "NUL"),
        ("a\x00b", "NUL"),
        ("\ud800", "surrogate"),  # lone high surrogate
        ("a\udbffb", "surrogate"),  # lone high surrogate, last of the range
        ("\udc00", "surrogate"),  # lone low surrogate
        ("a\udfffb", "surrogate"),  # lone low surrogate, last of the range
        ("\udc00\ud800", "surrogate"),  # a pair in the wrong order is two lone ones
    ],
)
def test_safe_text_rejects_unstorable_text(value: str, reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        TypeAdapter(SafeText).validate_python(value)


class _Body(BaseModel):
    name: SafeText


def _add_routes(app: FastAPI) -> None:
    router = APIRouter(route_class=DecimalJSONRoute)

    @router.post("/text")
    async def echo(body: _Body) -> dict[str, str]:
        return {"name": body.name}

    app.include_router(router, prefix="/_test")


async def _post_name(make_client: ClientFactory, escaped: str) -> Response:
    _, client = await make_client(configure=_add_routes)
    return await client.post(
        "/_test/text",
        content=f'{{"name": "{escaped}"}}',
        headers={"Content-Type": "application/json"},
    )


@pytest.mark.parametrize(
    ("escaped", "expected"),
    [
        ("Milk \\ud83e\\udd5b", "Milk 🥛"),  # a correctly paired escape is one character
        ("दूध, 牛奶", "दूध, 牛奶"),
    ],
)
async def test_valid_text_through_the_api(
    make_client: ClientFactory, escaped: str, expected: str
) -> None:
    response = await _post_name(make_client, escaped)

    assert response.status_code == 200
    assert response.json() == {"name": expected}


@pytest.mark.parametrize(
    "escaped", ["\\ud800", "a\\udbff", "\\udc00", "x\\udfffy", "\\udc00\\ud800", "a\\u0000b"]
)
async def test_unstorable_text_through_the_api_is_a_422(
    make_client: ClientFactory, escaped: str
) -> None:
    # JSON escapes reach Python as lone surrogates or NUL. They must stop at validation
    # instead of reaching PostgreSQL, which cannot encode or store them.
    response = await _post_name(make_client, escaped)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
