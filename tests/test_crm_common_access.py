"""Common client visibility never grants a business write or an export."""
import base64
from dataclasses import replace
import io
import uuid
import zipfile

import pytest

from crm import access, documents, exchange, storage, store
from crm.contract import CRMError
from test_crm_core import crm_world, call_body


@pytest.mark.parametrize("role", ["employee", "courier", "manager", "analyst", "observer"])
def test_all_roles_read_other_portfolios_without_assignment(crm_world, role):
    w = crm_world
    principal = replace(w["stranger"], role=role, read_all_contracts=True)
    portfolio = store.portfolio(principal)
    assert portfolio["total_contracts"] == 2
    card = store.card(principal, w["person"])
    assert {row["contract_uuid"] for row in card["contracts"]} == set(w["contracts"])
    assert not principal.all_contracts
    with storage.connect() as conn:
        assert not access.scoped_contracts(conn, principal)


def test_common_visibility_does_not_grant_any_contract_write(crm_world):
    w = crm_world
    principal = replace(w["stranger"], read_all_contracts=True)
    with storage.connect() as conn:
        for capability in ("call", "visit", "contact", "note", "promise", "task",
                           "reported_payment", "document", "accounting"):
            with pytest.raises(CRMError) as exc:
                access.contracts(conn, principal, w["contracts"], capability=capability)
            assert exc.value.status == 403
    with pytest.raises(CRMError):
        store.command(principal, call_body(w))
    assert store.card(principal, w["person"])["history"] == []


def test_assignment_revocation_keeps_reading_but_removes_writing(crm_world):
    w = crm_world
    principal = replace(w["member"], read_all_contracts=True)
    store.command(principal, call_body(w))
    with storage.connect() as conn:
        conn.execute("UPDATE crm_assignments SET ends_at='2026-01-02T00:00:00+00:00'")
    assert len(store.card(principal, w["person"])["history"]) == 1
    with pytest.raises(CRMError):
        store.command(principal, call_body(w))


def test_common_reader_can_download_but_not_replace_another_clients_document(crm_world):
    w = crm_world
    doc = str(uuid.uuid4())
    pdf = b"%PDF-1.4 fixture"
    documents.upload(w["member"], doc, w["contracts"][0], "test.pdf", "application/pdf", pdf)
    principal = replace(w["stranger"], read_all_contracts=True)
    row, path = documents.download(principal, doc)
    assert row["document_id"] == doc and path.read_bytes() == pdf
    with pytest.raises(CRMError):
        documents.upload(principal, str(uuid.uuid4()), w["contracts"][0], "test.pdf", "application/pdf", b"%PDF-1.4 changed")


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'


def _docx():
    book = io.BytesIO()
    with zipfile.ZipFile(book, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', '<document/>')
    return book.getvalue()


def test_document_content_must_match_the_declared_type_and_extension(crm_world):
    w = crm_world
    accepted = [('a.pdf', 'application/pdf', b'%PDF-1.4\n1 0 obj\n%%EOF'),
                ('b.PNG', 'image/png', PNG),
                ('c.jpeg', 'image/jpeg', b'\xff\xd8\xff\xe0' + bytes(16)),
                ('d.docx', DOCX, _docx()),
                ('e', 'image/png', PNG)]
    for name, media_type, data in accepted:
        assert documents.upload(w["member"], str(uuid.uuid4()), w["contracts"][0], name, media_type, data)["filename"] == name
    rejected = [('x.pdf', 'application/pdf', b'MZ\x90\x00\x03 executable'),  # executable as PDF
                ('x.pdf.exe', 'application/pdf', b'%PDF-1.4'),                # double extension
                ('x.png', 'image/png', b'%PDF-1.4'),                          # PDF as PNG
                ('x.docx', DOCX, b'PK\x03\x04 not a word book'),              # archive without the word part
                ('x.pdf', 'application/pdf', b'fixture')]                     # arbitrary bytes
    for name, media_type, data in rejected:
        with pytest.raises(CRMError) as denied:
            documents.upload(w["member"], str(uuid.uuid4()), w["contracts"][0], name, media_type, data)
        assert denied.value.code == "document_type" and denied.value.status == 422
    with storage.connect(readonly=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM crm_documents").fetchone()[0] == len(accepted)


def test_export_scope_does_not_inherit_common_read(crm_world):
    w = crm_world
    principal = replace(w["stranger"], read_all_contracts=True,
                        capabilities=frozenset({"exchange"}))
    with pytest.raises(CRMError) as exc:
        exchange.export(principal, {"operation_id": str(uuid.uuid4()), "period": "2026-11",
                                    "target_id": "test", "contract_ids": w["contracts"]})
    assert exc.value.status == 403


def test_from_uid_enables_common_read_only_for_server_selected_mode(crm_world):
    w = crm_world
    with storage.connect() as conn:
        old = access.from_uid(conn, w["stranger"].actor_uid)
        current = access.from_uid(conn, w["stranger"].actor_uid, common_read=True)
    assert not old.read_all_contracts
    assert current.read_all_contracts and not current.all_contracts
    assert current.capabilities == old.capabilities
