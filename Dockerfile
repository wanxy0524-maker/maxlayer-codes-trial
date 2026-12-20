FROM python:3.12-slim
WORKDIR /app
COPY app.py calc.html ./
ENV PORT=8080 DATA_DIR=/data
RUN mkdir -p /data/uploads
EXPOSE 8080
CMD ["python3", "app.py"]
