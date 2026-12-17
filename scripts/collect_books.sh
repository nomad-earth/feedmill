#!/bin/sh
# 在 KindleEar 容器内执行：投递结束后把本次生成的电子书收到底本目录。
# KindleEar 发完会删临时文件，所以必须在同一个容器生命周期里抢一份出来。
# 任何失败都不影响已经完成的投递。
mkdir -p /data/books 2>/dev/null

for d in /tmp /var/tmp /usr/kindleear /root /home /opt; do
  find "$d" -type f -mmin -180 -size +100k \
    \( -name '*.epub' -o -name '*.mobi' -o -name '*.azw3' \) \
    -exec cp -n {} /data/books/ \; 2>/dev/null
done

find / -xdev \( -path /proc -o -path /sys -o -path /data -o -path /tmp \) -prune -o \
  -type f -mmin -180 -size +100k \
  \( -name '*.epub' -o -name '*.mobi' -o -name '*.azw3' \) \
  -exec cp -n {} /data/books/ \; 2>/dev/null

ls -la /data/books 2>/dev/null || true
