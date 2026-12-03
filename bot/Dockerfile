# 采集器容器镜像（data_collector_hibt）：纯 Python，连币安+HiBT 写 MySQL，无界面。
FROM python:3.12-slim

WORKDIR /app

# 采集器只需这三个依赖（不需要 numpy/playwright）
RUN pip install --no-cache-dir pymysql cryptography websockets

# 只拷采集器真正用到的文件
COPY config.py db.py collector.py ./

# -u 让日志实时刷出（docker logs 能即时看到）
CMD ["python", "-u", "collector.py"]
