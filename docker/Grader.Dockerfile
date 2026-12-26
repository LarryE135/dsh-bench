# The compact grader only runs Python submissions and reads workbooks.
FROM python:3.12-slim-bookworm
RUN pip install --no-cache-dir openpyxl==3.1.5
ENV PYTHONDONTWRITEBYTECODE=1
