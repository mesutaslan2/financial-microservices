from fastapi import FastAPI, Depends, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional
import urllib.request
import json
import os
import time
from pathlib import Path
from .database import SessionLocal, engine, Base, Transaction

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Finans Servisi - İşlemler", description="Para Transferi Yönetimi")

# Yerelde localhost, Docker içinde servis adı (docker-compose.yml) kullanılır
FRAUD_URL = os.getenv("FRAUD_URL", "http://localhost:8003") + "/api/v1/fraud/check"
DENEME_SAYISI = 3      # Fraud servisi yanıt vermezse kaç kez denenecek
BEKLEME_SANIYE = 1     # Denemeler arasında kaç saniye beklenecek

# İşlemin alabileceği durumlar
PENDING = "pending"          # Kaydedildi, kontrol sonucu bekleniyor
APPROVED = "approved"        # Kontrol edildi, güvenli
SUSPICIOUS = "suspicious"    # Kontrol edildi, şüpheli
UNCHECKED = "unchecked"      # Fraud servisine ulaşılamadı, kontrol edilemedi

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

class TransactionCreate(BaseModel):
    sender_id: int
    receiver_id: int
    amount: float

def to_dict(tx: Transaction):
    return {
        "transaction_id": tx.id,
        "sender_id": tx.sender_id,
        "receiver_id": tx.receiver_id,
        "amount": tx.amount,
        "status": tx.status
    }

# Fraud servisine sorar ve işlemin yeni durumunu döndürür
def ask_fraud_service(transaction_id: int, sender_id: int, amount: float) -> str:
    data = json.dumps({
        "transaction_id": transaction_id,
        "sender_id": sender_id,
        "amount": amount
    }).encode('utf-8')

    for deneme in range(1, DENEME_SAYISI + 1):
        req = urllib.request.Request(FRAUD_URL, data=data, headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                result = json.loads(response.read())
            return SUSPICIOUS if result["status"] == "fraud_detected" else APPROVED
        except Exception as e:
            print(f"Uyarı: Fraud servisine ulaşılamadı ({deneme}/{DENEME_SAYISI}) - {e}")
            if deneme < DENEME_SAYISI:
                time.sleep(BEKLEME_SANIYE)
    return UNCHECKED

# Arka plan görevi: kontrolü yaptırır ve sonucu veritabanına yazar
def check_and_update(transaction_id: int):
    db = SessionLocal()
    try:
        tx = db.get(Transaction, transaction_id)
        tx.status = ask_fraud_service(tx.id, tx.sender_id, tx.amount)
        db.commit()
    finally:
        db.close()

# Kullanıcının gördüğü sayfa: http://localhost:8002
@app.get("/", include_in_schema=False)
def home_page():
    return FileResponse(Path(__file__).parent / "static" / "index.html")

@app.post("/api/v1/transactions/send", summary="Para Gönder")
def send_money(transaction: TransactionCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    if transaction.amount <= 0:
        raise HTTPException(status_code=400, detail="Transfer tutarı 0'dan büyük olmalıdır.")
    if transaction.sender_id == transaction.receiver_id:
        raise HTTPException(status_code=400, detail="Gönderen ve alıcı aynı olamaz.")

    # İşlem veritabanına "beklemede" (pending) olarak kaydedilir
    new_tx = Transaction(
        sender_id=transaction.sender_id,
        receiver_id=transaction.receiver_id,
        amount=transaction.amount,
        status=PENDING
    )
    db.add(new_tx)
    db.commit()
    db.refresh(new_tx)

    # Kontrol, kullanıcıya yanıt gönderildikten sonra arka planda çalışır
    background_tasks.add_task(check_and_update, new_tx.id)

    return {
        "message": "İşlem alındı ve anomali kontrol kuyruğuna gönderildi",
        "transaction_id": new_tx.id,
        "status": new_tx.status
    }

@app.get("/api/v1/transactions", summary="İşlemleri Listele")
def list_transactions(status: Optional[str] = None, db: Session = Depends(get_db)):
    query = db.query(Transaction)
    if status:
        query = query.filter(Transaction.status == status)
    return [to_dict(tx) for tx in query.order_by(Transaction.id.desc()).limit(50)]

@app.get("/api/v1/transactions/{transaction_id}", summary="İşlem Durumunu Sorgula")
def get_transaction(transaction_id: int, db: Session = Depends(get_db)):
    tx = db.get(Transaction, transaction_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="İşlem bulunamadı.")
    return to_dict(tx)

@app.post("/api/v1/transactions/{transaction_id}/recheck", summary="Kontrolü Tekrarla")
def recheck_transaction(transaction_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    tx = db.get(Transaction, transaction_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="İşlem bulunamadı.")
    if tx.status != UNCHECKED:
        raise HTTPException(status_code=400, detail="Yalnızca kontrol edilemeyen işlemler yeniden kontrol edilebilir.")

    tx.status = PENDING
    db.commit()
    background_tasks.add_task(check_and_update, tx.id)
    return {"message": "İşlem yeniden kontrole gönderildi", "transaction_id": tx.id, "status": tx.status}
