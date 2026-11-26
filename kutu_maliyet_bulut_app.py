import os
import json
import base64
import datetime
from io import BytesIO
from PIL import Image
import streamlit as st
import gspread
from google.oauth2.service_account import Credentials
from google import genai

# ==========================================
# 1. YAPILANDIRMA & SAYFA AYARLARI
# ==========================================
st.set_page_config(page_title="Meloribox Bulut Kutu Maliyeti", page_icon="📦", layout="wide")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]


@st.cache_resource
def google_sheets_baglan(creds_json_str: str, sheet_url_or_name: str):
    creds_dict = json.loads(creds_json_str)
    creds = Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
    gc = gspread.authorize(creds)
    if sheet_url_or_name.startswith("http"):
        sh = gc.open_by_url(sheet_url_or_name)
    else:
        sh = gc.open(sheet_url_or_name)
    return sh


def sayfalari_hazirla(sh):
    mevcut_sayfalar = [ws.title for ws in sh.worksheets()]

    if "Katalog" not in mevcut_sayfalar:
        ws_kat = sh.add_worksheet(title="Katalog", rows=500, cols=6)
        ws_kat.append_row(["Urun_Adi", "Alis_Maliyeti", "Satis_Fiyati", "Notlar", "Gorsel_Base64"])
    else:
        ws_kat = sh.worksheet("Katalog")

    if "Kutu_Ozetleri" not in mevcut_sayfalar:
        ws_ozet = sh.add_worksheet(title="Kutu_Ozetleri", rows=1000, cols=10)
        ws_ozet.append_row([
            "Tarih", "Kutu_Siparis_Adi", "Musteri", "Toplam_Parca",
            "Urunler_Maliyeti_TL", "Kutu_Ambalaj_TL", "Kargo_Payi_TL",
            "TOPLAM_MALIYET_TL", "Satis_Degeri_TL", "Tahmini_Kar_TL"
        ])
    else:
        ws_ozet = sh.worksheet("Kutu_Ozetleri")

    if "Urun_Detaylari" not in mevcut_sayfalar:
        ws_detay = sh.add_worksheet(title="Urun_Detaylari", rows=2000, cols=8)
        ws_detay.append_row([
            "Tarih", "Kutu_Siparis_Adi", "Musteri", "Urun_Adi",
            "Adet", "Birim_Maliyet_TL", "Toplam_Urun_Maliyeti_TL", "Toplam_Satis_Degeri_TL"
        ])
    else:
        ws_detay = sh.worksheet("Urun_Detaylari")

    return ws_kat, ws_ozet, ws_detay


def gorseli_base64_yap(uploaded_file) -> str:
    """Google Sheets hücre limitine (50.000 karakter) sığacak şekilde sıkıştırılmış thumbnail üretir."""
    img = Image.open(uploaded_file).convert("RGB")
    img.thumbnail((220, 220))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=65)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def base64_to_image(b64_str: str) -> Image.Image:
    return Image.open(BytesIO(base64.b64decode(b64_str)))


def katalog_getir(ws_kat) -> list:
    records = ws_kat.get_all_records()
    urunler = []
    for idx, r in enumerate(records, start=2):
        if r.get("Urun_Adi"):
            urunler.append({
                "row_idx": idx,
                "urun_adi": str(r["Urun_Adi"]).strip(),
                "alis_maliyeti": float(str(r.get("Alis_Maliyeti", 0)).replace(",", ".") or 0),
                "satis_fiyati": float(str(r.get("Satis_Fiyati", 0)).replace(",", ".") or 0),
                "notlar": str(r.get("Notlar", "")),
                "gorsel_b64": str(r.get("Gorsel_Base64", ""))
            })
    return urunler


# ==========================================
# 2. GEMINI VISION GÖRSEL TANIMA MOTORU
# ==========================================
def kutu_fotografini_analiz_et(api_key: str, kutu_img: Image.Image, katalog: list) -> dict:
    client = genai.Client(api_key=api_key)
    contents = []
    katalog_metni = "KATALOGDAKİ REFERANS ÜRÜNLER VE GÖRSELLERİ:\n"

    for idx, u in enumerate(katalog, start=1):
        katalog_metni += (
            f"{idx}. Ürün Adı: '{u['urun_adi']}' | Alış Maliyeti: {u['alis_maliyeti']} TL | "
            f"Satış: {u['satis_fiyati']} TL | Not: {u['notlar']}\n"
        )
        if u["gorsel_b64"]:
            try:
                contents.append(f"Referans Ürün {idx}: {u['urun_adi']}")
                contents.append(base64_to_image(u["gorsel_b64"]))
            except Exception:
                pass

    contents.append("ANALİZ EDİLECEK KUTU FOTOĞRAFI:")
    contents.append(kutu_img)

    prompt = f"""
Sen Meloribox stok ve maliyet asistanısın.
Yukarıda önce katalogdaki tekil ürünlerin referans fotoğrafları ve adları verildi, en sonda ise müşteriye hazırlanan bir kutunun içindeki ürünlerin toplu fotoğrafı yer alıyor.

{katalog_metni}

Görevin:
1. En sondaki KUTU FOTOĞRAFINI dikkatle incele ve kutunun içindeki her bir ürünü katalogdaki referans ürünlerle eşleştir.
2. Aynı üründen kutuda birden fazla varsa (örneğin 2 adet aynı kalem veya 3 adet aynı figür), adet sayısını ("adet") doğru say.
3. Katalogda olmayan veya emin olamadığın bir nesne görürsen "tanimlanamayanlar" listesine yaz.
4. Sadece katalogdaki "Ürün Adı" değerlerini birebir kullan.

Yanıtını yalnızca aşağıdaki geçerli JSON formatında döndür:
{{
  "eslesen_urunler": [
    {{"urun_adi": "Katalogdaki Tam Ad", "adet": 1, "guven": "Yüksek"}}
  ],
  "tanimlanamayanlar": ["Varsa katalog dışı ürün açıklaması"]
}}
"""
    contents.append(prompt)

    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=contents,
        config={
            "response_mime_type": "application/json",
            "temperature": 0.1,
        }
    )
    return json.loads(response.text)


# ==========================================
# 3. MOBİL UYUMLU WEB ARAYÜZÜ
# ==========================================
st.title("📦 Meloribox — Bulut & Mobil Kutu Maliyeti")

# Streamlit Secrets varsa otomatik oku, yoksa yan menüden al
default_gemini_key = st.secrets.get("GEMINI_API_KEY", os.environ.get("GEMINI_API_KEY", ""))
default_sheet_url = st.secrets.get("GOOGLE_SHEET_URL", os.environ.get("GOOGLE_SHEET_URL", ""))
default_gcp_json = ""
if "GCP_SERVICE_ACCOUNT_JSON" in st.secrets:
    val = st.secrets["GCP_SERVICE_ACCOUNT_JSON"]
    default_gcp_json = val if isinstance(val, str) else json.dumps(dict(val))

with st.sidebar:
    st.header("☁️ Bulut Bağlantı Ayarları")
    api_key = st.text_input("Gemini API Key", value=default_gemini_key, type="password")
    sheet_url = st.text_input(
        "Google E-Tablo Linki veya Adı",
        value=default_sheet_url,
        placeholder="https://docs.google.com/spreadsheets/d/..."
    )
    gcp_json = st.text_area(
        "Google Service Account JSON",
        value=default_gcp_json,
        height=120,
        placeholder='{"type": "service_account", ...}'
    )
    if sheet_url.startswith("http"):
        st.link_button("📊 Google E-Tabloyu Aç", sheet_url, use_container_width=True)

if not (api_key and sheet_url and gcp_json):
    st.info("👈 Başlamak için sol menüden **Gemini API Key**, **Google E-Tablo Linki** ve **Service Account JSON** bilgilerini girin (veya Streamlit Secrets'a kaydedin).")
    st.stop()

try:
    sh = google_sheets_baglan(gcp_json, sheet_url)
    ws_kat, ws_ozet, ws_detay = sayfalari_hazirla(sh)
except Exception as e:
    st.error(f"Google E-Tablolar bağlantı hatası: {e}")
    st.stop()

tab1, tab2 = st.tabs(["📸 1. Kutuyu Çek & Maliyet Hesapla", "🏷️ 2. Ürün Kataloğu (Google Sheets)"])

# ------------------------------------------
# SEKME 2: BULUT ÜRÜN KATALOĞU
# ------------------------------------------
with tab2:
    st.subheader("Tekil Ürün Ekle (Tüm Cihazlarla Eşitlenir)")
    with st.form("bulut_urun_form", clear_on_submit=True):
        u_ad = st.text_input("Ürün Adı *", placeholder="Örn: Pembe 3D Kedi Figürü")
        c1, c2 = st.columns(2)
        with c1:
            u_maliyet = st.number_input("Alış / Üretim Maliyeti (TL) *", min_value=0.0, step=1.0)
        with c2:
            u_satis = st.number_input("Satış Değeri (TL)", min_value=0.0, step=1.0)
        u_foto = st.file_uploader("Ürünün Tekil Fotoğrafı *", type=["jpg", "jpeg", "png", "webp"])
        u_not = st.text_input("Ayırt Edici Not (Opsiyonel)", placeholder="Örn: Küçük boy, mat pembe")

        if st.form_submit_button("☁️ Kataloğa Kaydet", use_container_width=True):
            if not u_ad or not u_foto or u_maliyet <= 0:
                st.error("Lütfen Ürün Adı, Maliyet ve Fotoğraf alanlarını doldurun.")
            else:
                b64_img = gorseli_base64_yap(u_foto)
                mevcut = katalog_getir(ws_kat)
                eslesen = next((x for x in mevcut if x["urun_adi"].lower() == u_ad.strip().lower()), None)
                if eslesen:
                    ws_kat.update(f"A{eslesen['row_idx']}:E{eslesen['row_idx']}", [[
                        u_ad.strip(), u_maliyet, u_satis, u_not.strip(), b64_img
                    ]])
                    st.success(f"🔄 '{u_ad}' güncellendi!")
                else:
                    ws_kat.append_row([u_ad.strip(), u_maliyet, u_satis, u_not.strip(), b64_img])
                    st.success(f"✅ '{u_ad}' Google E-Tablolar kataloğuna kaydedildi!")

    st.divider()
    st.subheader("Kayıtlı Bulut Kataloğu")
    katalog_listesi = katalog_getir(ws_kat)
    if not katalog_listesi:
        st.warning("Katalog boş. Yukarıdan ürünlerinizi ekleyin.")
    else:
        for u in katalog_listesi:
            col_img, col_txt, col_del = st.columns([1, 4, 1])
            with col_img:
                if u["gorsel_b64"]:
                    st.image(base64_to_image(u["gorsel_b64"]), width=65)
            with col_txt:
                st.markdown(f"**{u['urun_adi']}** — Maliyet: `{u['alis_maliyeti']:.2f} TL` | Satış: `{u['satis_fiyati']:.2f} TL`")
                if u["notlar"]:
                    st.caption(u["notlar"])
            with col_del:
                if st.button("🗑️", key=f"del_{u['row_idx']}"):
                    ws_kat.delete_rows(u["row_idx"])
                    st.rerun()

# ------------------------------------------
# SEKME 1: TELEFONDAN KUTU ANALİZİ
# ------------------------------------------
with tab1:
    katalog = katalog_getir(ws_kat)
    if not katalog:
        st.warning("⚠️ Önce '2. Ürün Kataloğu' sekmesinden ürün fotoğraflarını ve maliyetlerini kaydedin.")
    else:
        kutu_foto = st.file_uploader("📷 Kutu Fotoğrafı Çek veya Yükle", type=["jpg", "jpeg", "png", "webp"])
        if kutu_foto:
            st.image(kutu_foto, caption="Çekilen Kutu Fotoğrafı", use_container_width=True)

        c_k1, c_k2 = st.columns(2)
        with c_k1:
            kutu_adi = st.text_input("Kutu / Sipariş Kodu", value=f"Kutu #{datetime.datetime.now().strftime('%d%m-%H%M')}")
        with c_k2:
            musteri_adi = st.text_input("Müşteri Adı", placeholder="Örn: Neda")

        c_m1, c_m2 = st.columns(2)
        with c_m1:
            ambalaj_maliyet = st.number_input("Kutu + Pelur + Süsleme (TL)", min_value=0.0, value=35.0, step=5.0)
        with c_m2:
            kargo_maliyet = st.number_input("Kargo Maliyeti Payı (TL)", min_value=0.0, value=0.0, step=5.0)

        if kutu_foto and st.button("🔍 Ürünleri Tanı ve Hesapla", type="primary", use_container_width=True):
            with st.spinner("Gemini Vision kutudaki ürünleri sayıyor..."):
                k_img = Image.open(kutu_foto).convert("RGB")
                k_img.thumbnail((1200, 1200))
                sonuc = kutu_fotografini_analiz_et(api_key, k_img, katalog)
                st.session_state["bulut_son_analiz"] = sonuc

        if "bulut_son_analiz" in st.session_state:
            sonuc = st.session_state["bulut_son_analiz"]
            st.divider()
            st.subheader("🧾 Tespit Edilen Ürünler")

            if sonuc.get("tanimlanamayanlar"):
                st.warning(f"⚠️ Tanımlanamayan nesneler: {', '.join(sonuc['tanimlanamayanlar'])}")

            katalog_map = {u["urun_adi"]: u for u in katalog}
            onayli_satirlar = []

            for i, item in enumerate(sonuc.get("eslesen_urunler", [])):
                ad = item.get("urun_adi", "")
                if ad in katalog_map:
                    c_u, c_a, c_t = st.columns([4, 2, 2])
                    with c_u:
                        secili_ad = st.selectbox(
                            f"Ürün {i+1}",
                            options=list(katalog_map.keys()),
                            index=list(katalog_map.keys()).index(ad),
                            key=f"b_urun_{i}"
                        )
                    with c_a:
                        adet = st.number_input("Adet", min_value=0, value=int(item.get("adet", 1)), step=1, key=f"b_adet_{i}")
                    with c_t:
                        birim_m = katalog_map[secili_ad]["alis_maliyeti"]
                        st.metric("Tutar", f"{adet * birim_m:.2f} TL")

                    if adet > 0:
                        onayli_satirlar.append({
                            "urun_adi": secili_ad,
                            "adet": adet,
                            "birim_maliyet": birim_m,
                            "birim_satis": katalog_map[secili_ad]["satis_fiyati"]
                        })

            with st.expander("➕ Eksik Ürün Varsa Manuel Ekle"):
                ek_urun = st.selectbox("Katalogdan Seç", options=["Seçiniz..."] + list(katalog_map.keys()))
                ek_adet = st.number_input("Adet", min_value=1, value=1, step=1)
                if ek_urun != "Seçiniz...":
                    onayli_satirlar.append({
                        "urun_adi": ek_urun,
                        "adet": ek_adet,
                        "birim_maliyet": katalog_map[ek_urun]["alis_maliyeti"],
                        "birim_satis": katalog_map[ek_urun]["satis_fiyati"]
                    })

            urunler_toplam = sum(x["adet"] * x["birim_maliyet"] for x in onayli_satirlar)
            satis_toplam = sum(x["adet"] * x["birim_satis"] for x in onayli_satirlar)
            genel_maliyet = urunler_toplam + ambalaj_maliyet + kargo_maliyet
            tahmini_kar = satis_toplam - genel_maliyet

            m1, m2, m3 = st.columns(3)
            m1.metric("Ürünler Maliyeti", f"{urunler_toplam:.2f} TL")
            m2.metric("KUTU TOPLAM MALİYETİ", f"{genel_maliyet:.2f} TL")
            m3.metric("Tahmini Kâr", f"{tahmini_kar:.2f} TL")

            if st.button("📊 Google E-Tablolar'a Kaydet", type="primary", use_container_width=True):
                if not onayli_satirlar:
                    st.error("En az 1 ürün seçili olmalıdır.")
                else:
                    tarih_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
                    toplam_parca = sum(x["adet"] for x in onayli_satirlar)

                    ws_ozet.append_row([
                        tarih_str, kutu_adi, musteri_adi, toplam_parca,
                        round(urunler_toplam, 2), round(ambalaj_maliyet, 2), round(kargo_maliyet, 2),
                        round(genel_maliyet, 2), round(satis_toplam, 2), round(tahmini_kar, 2)
                    ])

                    detay_satirlari = [
                        [
                            tarih_str, kutu_adi, musteri_adi, s["urun_adi"],
                            s["adet"], round(s["birim_maliyet"], 2),
                            round(s["adet"] * s["birim_maliyet"], 2),
                            round(s["adet"] * s["birim_satis"], 2)
                        ]
                        for s in onayli_satirlar
                    ]
                    ws_detay.append_rows(detay_satirlari)

                    st.success("✅ Google E-Tablolar'a anında işlendi! Telefonundaki E-Tablolar uygulamasından görebilirsin.")
                    del st.session_state["bulut_son_analiz"]
