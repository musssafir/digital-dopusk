Цифровой допуск

После скачивания проекта необходимо открыть терминал и выполнить команды:

git clone https://github.com/musssafir/digital-dopusk.git

cd digital-dopusk

py -3.8 -m venv venv

.\venv\Scripts\Activate.ps1

pip install -r requirements.txt

python manage.py migrate

python manage.py createsuperuser

python manage.py runserver

После запуска сервера приложение доступно в браузере по адресу http://127.0.0.1:8000/
