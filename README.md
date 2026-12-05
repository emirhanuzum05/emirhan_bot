# Trading Analiz ve Sinyal Botu

Altın, Brent Petrol, BTC, ETH ve SOL için çoklu zaman dilimli, kural tabanlı ve risk yönetimi merkezli analiz botu.

## Önemli Uyarı
Bu sistem olasılıksal çalışır; hiçbir indikatör veya bot kesin kâr garantisi vermez. Varsayılan çalışma modu `DRY_RUN=True` şeklindedir.

## Faz 0 Hızlı Başlangıç (Windows PowerShell)
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
pytest
python -m src.app.main