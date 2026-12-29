import os
import tempfile

# Testler gerçek veritabanına dokunmaz, geçici bir dosya kullanır
db_dosyasi = os.path.join(tempfile.mkdtemp(), "test.db").replace("\\", "/")
os.environ["TRANSACTION_DB_URL"] = "sqlite:///" + db_dosyasi

import pytest
from fastapi.testclient import TestClient
from fraud_service.main import TransactionEvent, check_fraud
from transaction_service import main

client = TestClient(main.app)
URL = "/api/v1/transactions"

# Ağ yerine Fraud servisinin kuralı doğrudan çağrılır
def fraud_acik(transaction_id, sender_id, amount):
    sonuc = check_fraud(TransactionEvent(transaction_id=transaction_id, sender_id=sender_id, amount=amount))
    return main.SUSPICIOUS if sonuc["status"] == "fraud_detected" else main.APPROVED

def gonder(tutar, alici=2):
    return client.post(URL + "/send", json={"sender_id": 1, "receiver_id": alici, "amount": tutar})

@pytest.mark.parametrize("tutar, beklenen", [(500, "approved"), (10000, "approved"), (15000, "suspicious")])
def test_kontrol_sonucu_isleme_yazilir(monkeypatch, tutar, beklenen):
    monkeypatch.setattr(main, "ask_fraud_service", fraud_acik)
    yanit = gonder(tutar).json()
    assert yanit["status"] == "pending"
    assert client.get(f"{URL}/{yanit['transaction_id']}").json()["status"] == beklenen

def test_gecersiz_istekler_reddedilir():
    assert gonder(-5).status_code == 400
    assert gonder(100, alici=1).status_code == 400
    assert client.get(URL + "/999999").status_code == 404

def test_fraud_kapaliyken_kayit_durur_sonra_tekrar_kontrol_edilir(monkeypatch):
    monkeypatch.setattr(main, "FRAUD_URL", "http://127.0.0.1:9/kapali")
    monkeypatch.setattr(main, "BEKLEME_SANIYE", 0)
    tx_id = gonder(15000).json()["transaction_id"]
    assert client.get(f"{URL}/{tx_id}").json()["status"] == "unchecked"

    monkeypatch.setattr(main, "ask_fraud_service", fraud_acik)
    assert client.post(f"{URL}/{tx_id}/recheck").status_code == 200
    assert client.get(f"{URL}/{tx_id}").json()["status"] == "suspicious"

def test_para_gonder_sayfasi_acilir():
    yanit = client.get("/")
    assert yanit.status_code == 200
    assert "Para Gönder" in yanit.text
