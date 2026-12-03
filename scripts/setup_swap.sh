#!/usr/bin/env bash
# 在 VM 上建立 /swapfile（預設 1G）。可重複執行：
# 偵測到已有 swap 時會詢問是否重新分配大小；-y 代表不詢問直接執行。
#
# 用法：
#   sudo bash setup_swap.sh          # 建立 1G swap（已存在則詢問）
#   sudo bash setup_swap.sh 2G       # 指定大小
#   sudo bash setup_swap.sh 1G -y    # 不詢問，直接建立／重新分配
set -euo pipefail

SWAP_FILE="${SWAP_FILE:-/swapfile}"
SIZE="1G"
ASSUME_YES=0

for arg in "$@"; do
    case "$arg" in
        -y|--yes) ASSUME_YES=1 ;;
        -*) echo "未知參數：$arg"; exit 1 ;;
        *) SIZE="$arg" ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "[ERROR] 請用 sudo 執行：sudo bash $0 $SIZE"
    exit 1
fi

to_bytes() { numfmt --from=iec "$1"; }
TARGET_BYTES="$(to_bytes "$SIZE")" || { echo "[ERROR] 大小格式錯誤（例：1G、512M）"; exit 1; }

active_swaps="$(swapon --show=NAME,TYPE,SIZE --noheadings || true)"
current_file_size="$(stat -c %s "$SWAP_FILE" 2>/dev/null || echo 0)"

if [ -n "$active_swaps" ]; then
    echo "偵測到目前已有 swap："
    echo "$active_swaps" | sed 's/^/  /'
fi

# 已經是同一個檔案、同樣大小 → 不用動
if [ "$current_file_size" = "$TARGET_BYTES" ] \
    && echo "$active_swaps" | awk '{print $1}' | grep -qx "$SWAP_FILE"; then
    echo "[OK] $SWAP_FILE 已是 $SIZE，無需變更。"
    free -h | sed 's/^/  /'
    exit 0
fi

if [ -n "$active_swaps" ] || [ "$current_file_size" != "0" ]; then
    echo
    echo "[警告] 目前已有 swap 或既有 $SWAP_FILE（大小 $(numfmt --to=iec "$current_file_size" 2>/dev/null || echo 0)）。"
    if [ "$ASSUME_YES" -ne 1 ]; then
        read -r -p "是否重新分配 $SWAP_FILE 為 $SIZE？（其他分割區的 swap 不會被更動）[y/N] " answer
        case "$answer" in
            y|Y|yes|YES) ;;
            *) echo "已取消，未做任何變更。"; exit 0 ;;
        esac
    fi
fi

# 只處理我們自己的 /swapfile，不動系統分割區
if [ -n "$active_swaps" ] && echo "$active_swaps" | awk '{print $1}' | grep -qvx "$SWAP_FILE"; then
    echo "[警告] 系統已有其他 swap 裝置（非 $SWAP_FILE），本次只新增 $SWAP_FILE，不會移除它們。"
fi

if echo "$active_swaps" | awk '{print $1}' | grep -qx "$SWAP_FILE"; then
    echo "關閉現有 $SWAP_FILE..."
    swapoff "$SWAP_FILE"
fi
rm -f "$SWAP_FILE"

echo "建立 $SIZE 的 $SWAP_FILE..."
if ! fallocate -l "$SIZE" "$SWAP_FILE" 2>/dev/null; then
    echo "fallocate 不支援，改用 dd..."
    dd if=/dev/zero of="$SWAP_FILE" bs=1M count=$((TARGET_BYTES / 1024 / 1024)) status=none
fi
chmod 600 "$SWAP_FILE"
mkswap "$SWAP_FILE" >/dev/null
if ! swapon "$SWAP_FILE"; then
    echo "[ERROR] swapon 失敗，移除 $SWAP_FILE"
    rm -f "$SWAP_FILE"
    exit 1
fi

# 寫入 fstab，開機自動掛載（只寫一次）
if ! grep -q "^${SWAP_FILE}[[:space:]]" /etc/fstab; then
    echo "$SWAP_FILE none swap sw 0 0" >> /etc/fstab
    echo "已加入 /etc/fstab（開機自動掛載）"
fi

echo
echo "[完成] 目前 swap："
swapon --show | sed 's/^/  /'
free -h | sed 's/^/  /'
