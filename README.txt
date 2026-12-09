MUSIQA BOT (ko'p manbali)

Qidiruv va yuklash zanjiri:  YouTube -> SoundCloud -> Audius -> Deezer(30s parcha)
 - Qidiruvda: manba natija bermasa yoki xato bersa, keyingisiga o'tadi.
 - Yuklashda: tanlangan manba yuklay olmasa, shu qo'shiq boshqa manbalardan topib yuklanadi.
 - Manbalar tartibi: SOURCES o'zgaruvchisi (masalan: soundcloud,youtube,audius).
 - Admin buyrug'i /manba — barcha manbalar hozir ishlayotganini tekshiradi.

Lokal ishga tushirish: .env.example ni .env ga nusxalab to'ldiring, so'ng
    pip install -r requirements.txt
    python bot.py
(ffmpeg kerak: winget install ffmpeg)

RENDER'GA QO'YISH
1) Kodni GitHub'ga yuklang (.env ni YUKLAMANG).
2) Render -> New -> Blueprint (render.yaml) yoki Web Service -> Runtime: Docker.
3) Environment: BOT_TOKENS, ADMIN_IDS ni kiriting.
4) Bepul rejada servis 15 daqiqa so'rovsiz qolsa uxlaydi -> botni uyg'oq tutish uchun
   uptimerobot.com'da https://<servis>.onrender.com/health ga har 5 daqiqada ping qo'ying.
5) YouTube Render IP'sini ko'pincha bloklaydi. Shunda bot avtomatik SoundCloud/Audius'ga
   o'tadi. YouTube'ni ham ishlatish uchun brauzerdan cookies.txt eksport qilib
   (YT_COOKIES o'zgaruvchisiga matnini qo'ying yoki Secret File + COOKIES_FILE).
6) users.json va file_cache.json bepul rejada har deployda o'chadi (pullik rejada Disk ulang).
