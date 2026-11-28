import requests
import time
import os
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from datetime import datetime, timedelta
import pytz

JST = pytz.timezone('Asia/Tokyo')
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")

CHECK_INTERVAL_SECONDS = 60
EXIT_BEFORE_NEXT_SLOT = timedelta(minutes=5)
START_SLOTS = [0, 6, 12, 18]  # JST 启动点

EARTHQUAKE_URL = "https://www.data.jma.go.jp/multi/quake/index.html?lang=jp"


def make_driver():
    options = Options()
    options.add_argument('--headless')
    options.add_argument('--disable-gpu')
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-dev-shm-usage')
    return webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=options)


def seconds_until_next_slot():
    now = datetime.now(JST)
    candidates = []
    for day_offset in (0, 1):
        base = now.date() + timedelta(days=day_offset)
        for h in START_SLOTS:
            candidate = JST.localize(datetime(base.year, base.month, base.day, h, 0, 0))
            if candidate > now:
                candidates.append(candidate)
    next_slot = min(candidates)
    return (next_slot - now).total_seconds(), next_slot


def wait_for_table(driver, timeout=15):
    WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CLASS_NAME, 'quakeindex_table'))
    )
    rows = driver.find_elements(By.CSS_SELECTOR, '.quakeindex_table tr')
    if len(rows) <= 1:
        raise RuntimeError("表格只有表头，没有数据行")
    return rows


def convert_to_japan_time(utc_time_str):
    utc_time = datetime.strptime(utc_time_str, "%Y/%m/%d %H:%M")
    utc_time = pytz.utc.localize(utc_time)
    return utc_time.astimezone(JST).strftime("%Y/%m/%d %H:%M")


def fetch_and_parse(driver):
    driver.get(EARTHQUAKE_URL)
    rows = wait_for_table(driver)
    data = []
    for row in rows[1:]:
        cols = row.find_elements(By.TAG_NAME, 'td')
        if len(cols) > 4:
            earthquake_time = convert_to_japan_time(cols[0].text.strip())
            location = cols[1].text.strip()
            magnitude = cols[2].text.strip()
            max_intensity = cols[3].text.strip()
            announcement_time = convert_to_japan_time(cols[4].text.strip())
            data.append([earthquake_time, location, magnitude, max_intensity, announcement_time])
    return data


def load_saved_data():
    url = "https://raw.githubusercontent.com/BILILICHENG/JPJSJH-DV-AUTO/refs/heads/main/earthquake_data.txt"
    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        return response.text.splitlines()
    except Exception as e:
        print(f"拉取 GitHub 基准数据失败，使用本地文件或空基准：{e}")
        try:
            with open('earthquake_data.txt', 'r', encoding='utf-8') as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []


def send_batches(new_data):
    new_data_sorted = sorted(
        new_data,
        key=lambda line: datetime.strptime(line.split('=')[0], "%Y/%m/%d %H:%M")
    )
    batches = [new_data_sorted[i:i + 5] for i in range(0, len(new_data_sorted), 5)]
    for idx, batch in enumerate(batches, start=1):
        message = ""
        for line in batch:
            parts = line.strip().split('=')
            message += (
                f"震央地名：{parts[1]}\n"
                f"マグニチュード：{parts[2]}\n"
                f"最大震度：{parts[3]}\n"
                f"地震検知日時：{parts[0]}\n"
                f"気象庁発表日時：{parts[4]}\n------------\n"
            )
        try:
            resp = requests.post(DISCORD_WEBHOOK_URL, json={"content": message}, timeout=30)
            if resp.status_code == 204:
                print(f"第 {idx}/{len(batches)} 批已成功发送 Discord！")
            else:
                print(f"发送第 {idx}/{len(batches)} 批 Discord 时发生错误：{resp.status_code}")
                print("错误信息：", resp.text)
                print("停止后续发送。")
                return False
        except Exception as e:
            print(f"发送第 {idx}/{len(batches)} 批时出现异常：{e}，停止后续发送。")
            return False
        if idx < len(batches):
            time.sleep(1)
    return True


def main():
    saved_data = load_saved_data()
    print(f"初始基准数据：{len(saved_data)} 条")

    driver = make_driver()
    try:
        while True:
            remaining, next_slot = seconds_until_next_slot()
            if remaining <= EXIT_BEFORE_NEXT_SLOT.total_seconds():
                print(f"距离下一个启动点 {next_slot.strftime('%Y/%m/%d %H:%M')} 仅剩 {int(remaining)} 秒，主动退出循环。")
                break

            print(f"[{datetime.now(JST).strftime('%Y/%m/%d %H:%M:%S')}] 开始抓取，距下一启动点 {int(remaining)} 秒")

            try:
                data = fetch_and_parse(driver)
            except Exception as e:
                print(f"抓取/解析失败：{e}")
                time.sleep(CHECK_INTERVAL_SECONDS)
                continue

            if not data:
                print("没有数据。")
                time.sleep(CHECK_INTERVAL_SECONDS)
                continue

            formatted_data = [f"{r[0]}={r[1]}={r[2]}={r[3]}={r[4]}" for r in data]
            new_data = [line for line in formatted_data if line not in saved_data]

            if new_data:
                with open('latest_earthquake_data.txt', 'w', encoding='utf-8') as f:
                    f.writelines([line + "\n" for line in new_data])
                with open('earthquake_data.txt', 'w', encoding='utf-8') as f:
                    f.writelines([line + "\n" for line in formatted_data])
                saved_data = formatted_data
                print(f"发现 {len(new_data)} 条新数据，开始发送 Discord。")
                send_batches(new_data)
            else:
                print("没有新的数据。")

            time.sleep(CHECK_INTERVAL_SECONDS)
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
