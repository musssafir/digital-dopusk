import re
from pathlib import Path

from django.core.exceptions import ValidationError


MAX_DOCUMENT_SIZE = 5 * 1024 * 1024
DOCUMENT_CONTENT_TYPES = {
    '.pdf': 'application/pdf',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.png': 'image/png',
}
PNG_HEADER = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
PNG_END = b'\x00\x00\x00\x00IEND\xaeB\x60\x82'


def validate_document_file(uploaded_file):
    if uploaded_file.size == 0:
        raise ValidationError('Файл пуст')
    if uploaded_file.size > MAX_DOCUMENT_SIZE:
        raise ValidationError('Размер файла не должен превышать 5 МБ')

    extension = Path(uploaded_file.name).suffix.lower()
    if extension not in DOCUMENT_CONTENT_TYPES:
        raise ValidationError('Допустимы только PDF, JPG, JPEG и PNG')

    try:
        uploaded_file.seek(0)
        header = uploaded_file.read(33)
        uploaded_file.seek(max(0, uploaded_file.size - 1024))
        tail = uploaded_file.read(1024)
    finally:
        uploaded_file.seek(0)

    if extension == '.pdf':
        valid = re.match(rb'%PDF-[12]\.[0-9][\r\n]', header) and (
            tail.rstrip().endswith(b'%%EOF')
        )
    elif extension in ('.jpg', '.jpeg'):
        valid = (
            uploaded_file.size >= 8
            and header.startswith(b'\xff\xd8\xff')
            and tail.endswith(b'\xff\xd9')
        )
    else:
        valid = (
            uploaded_file.size >= 45
            and header.startswith(PNG_HEADER)
            and tail.endswith(PNG_END)
        )

    if not valid:
        raise ValidationError('Содержимое файла не соответствует его формату')

    return DOCUMENT_CONTENT_TYPES[extension]
