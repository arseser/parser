"""
Парсер организаций с Яндекс.Карт.

ВАЖНО:
- Верстка Яндекс.Карт часто меняется, поэтому CSS-селекторы ниже могут
  устареть. Если парсер перестал что-то находить — открой карты в браузере,
  открой DevTools (F12 -> вкладка Elements) и обнови соответствующие селекторы
  (искать по атрибуту class, начинающемуся на нужное имя блока).
- Автоматический сбор данных с Яндекс.Карт может противоречить
  пользовательскому соглашению сервиса. Используй скрипт аккуратно,
  с разумными паузами между запросами, и на свой риск.
"""

import argparse
import logging
import os
import random
import time
from dataclasses import dataclass, asdict
from typing import List, Optional, Tuple

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    StaleElementReferenceException,
)
from bs4 import BeautifulSoup
import pandas as pd

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("yandex_maps_parser")


@dataclass
class Organization:
    name: str
    address: str
    phone: str
    url: str
    rating: Optional[float]
    reviews_count: Optional[int]


def build_driver(headless: bool = True) -> webdriver.Chrome:
    options = Options()
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1400,1000")
    options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
    # В Docker-контейнере на Render chromium обычно лежит здесь:
    chrome_bin = "/usr/bin/chromium"
    if os.path.exists(chrome_bin):
        options.binary_location = chrome_bin

    service = Service()  # selenium 4.6+ сам найдёт chromedriver в PATH
    driver = webdriver.Chrome(service=service, options=options)
    driver.set_page_load_timeout(30)
    return driver


def random_sleep(a: float = 1.0, b: float = 2.5):
    time.sleep(random.uniform(a, b))


def open_search(driver: webdriver.Chrome, query: str):
    url = f"https://yandex.ru/maps/?text={query}"
    logger.info(f"Открываю: {url}")
    driver.get(url)
    try:
        WebDriverWait(driver, 15).until(
            EC.presence_of_element_located(
                (By.CSS_SELECTOR, "div[class*='search-list-view']")
            )
        )
    except TimeoutException:
        logger.warning("Список результатов не появился за 15 секунд (возможно, капча или блокировка).")
    random_sleep()


def scroll_results_list(driver: webdriver.Chrome, target_count: int, max_scrolls: int = 40):
    """Скроллит список результатов слева, чтобы подгрузить больше карточек."""
    try:
        scroll_container = driver.find_element(
            By.CSS_SELECTOR, "div[class*='scroll__container']"
        )
    except NoSuchElementException:
        logger.warning("Не нашёл контейнер скролла результатов — возможно, верстка изменилась.")
        return

    last_count = 0
    stagnant_rounds = 0

    for _ in range(max_scrolls):
        cards = driver.find_elements(By.CSS_SELECTOR, "a[class*='link-overlay']")
        current_count = len(cards)
        logger.info(f"Загружено карточек: {current_count}")

        if current_count >= target_count:
            break

        if current_count == last_count:
            stagnant_rounds += 1
            if stagnant_rounds >= 3:
                logger.info("Список больше не подгружается — похоже, это все результаты.")
                break
        else:
            stagnant_rounds = 0

        last_count = current_count

        driver.execute_script(
            "arguments[0].scrollTop = arguments[0].scrollHeight", scroll_container
        )
        random_sleep(1.2, 2.2)


def collect_card_links(driver: webdriver.Chrome, limit: int) -> List[str]:
    links = []
    seen = set()
    elements = driver.find_elements(By.CSS_SELECTOR, "a[class*='link-overlay']")
    for el in elements:
        href = el.get_attribute("href")
        if href and href not in seen and "/maps/org/" in href:
            seen.add(href)
            links.append(href)
        if len(links) >= limit:
            break
    logger.info(f"Собрано ссылок на карточки: {len(links)}")
    return links


def _text_or_none(soup: BeautifulSoup, selector: str) -> Optional[str]:
    el = soup.select_one(selector)
    return el.get_text(strip=True) if el else None


def extract_organization(
    driver: webdriver.Chrome, url: str
) -> Optional[Tuple[Organization, Optional[str]]]:
    logger.info(f"Открываю карточку: {url}")
    driver.get(url)
    try:
        WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.CSS_SELECTOR, "h1")))
    except TimeoutException:
        logger.warning(f"Карточка не загрузилась вовремя: {url}")
        return None

    random_sleep(1.5, 2.5)

    # Пытаемся раскрыть телефон, если он скрыт за кнопкой "показать телефон"
    try:
        phone_btn = driver.find_element(
            By.CSS_SELECTOR,
            "div[class*='card-phones-view'] button, a[class*='phones-view']",
        )
        phone_btn.click()
        random_sleep(0.8, 1.5)
    except NoSuchElementException:
        pass
    except Exception as e:
        logger.debug(f"Не удалось кликнуть по кнопке телефона: {e}")

    soup = BeautifulSoup(driver.page_source, "html.parser")

    name = _text_or_none(soup, "h1[class*='orgpage-header-view__header']") or _text_or_none(
        soup, "h1"
    )
    address = _text_or_none(
        soup, "a[class*='business-contacts-view__address']"
    ) or _text_or_none(soup, "div[class*='business-contacts-view__address']")

    phone = None
    phone_el = soup.select_one("a[href^='tel:']")
    if phone_el:
        phone = phone_el.get("href", "").replace("tel:", "").strip()
    if not phone:
        phone = _text_or_none(soup, "span[class*='card-phones-view__number']")

    website = _text_or_none(soup, "a[class*='business-urls-view__link']") or _text_or_none(
        soup, "div[class*='business-urls-view']"
    )

    rating = None
    rating_text = _text_or_none(
        soup, "span[class*='business-rating-badge-view__rating-text']"
    )
    if rating_text:
        rating_text = rating_text.replace(",", ".").strip()
        try:
            rating = float(rating_text)
        except ValueError:
            rating = None

    reviews_count = None
    reviews_text = _text_or_none(
        soup, "div[class*='business-rating-amount-view'] span"
    ) or _text_or_none(soup, "span[class*='business-review-view__count']")
    if reviews_text:
        digits = "".join(ch for ch in reviews_text if ch.isdigit())
        if digits:
            reviews_count = int(digits)

    if not name:
        logger.warning(f"Не удалось извлечь название для {url}, пропускаю карточку.")
        return None

    org = Organization(
        name=name,
        address=address or "",
        phone=phone or "",
        url=url,
        rating=rating,
        reviews_count=reviews_count,
    )
    return org, website


def passes_filters(org: Organization, website: Optional[str]) -> bool:
    has_website = bool(website and website.strip())
    has_phone = bool(org.phone and org.phone.strip())
    if has_website:
        logger.info(f"Пропуск (есть сайт): {org.name}")
        return False
    if not has_phone:
        logger.info(f"Пропуск (нет телефона): {org.name}")
        return False
    return True


def phone_to_whatsapp_format(phone: str) -> str:
    """Приводит номер к виду, который принимает wa.me (только цифры, с кодом страны)."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if digits.startswith("8") and len(digits) == 11:
        digits = "7" + digits[1:]
    return digits


def run_parser(
    query: str,
    count: int,
    headless: bool = True,
    output_path: str = "results.csv",
    pause_between: tuple = (2.0, 4.0),
) -> str:
    driver = build_driver(headless=headless)
    results: List[Organization] = []

    try:
        open_search(driver, query)
        scroll_results_list(driver, target_count=count * 3)  # с запасом — часть отсеется фильтрами
        links = collect_card_links(driver, limit=count * 5)

        for link in links:
            if len(results) >= count:
                break
            try:
                extracted = extract_organization(driver, link)
            except (StaleElementReferenceException, TimeoutException) as e:
                logger.warning(f"Ошибка при обработке {link}: {e}")
                continue

            if not extracted:
                continue
            org, website = extracted

            if passes_filters(org, website):
                org.phone = phone_to_whatsapp_format(org.phone) or org.phone
                results.append(org)
                logger.info(f"Добавлено: {org.name} ({len(results)}/{count})")

            random_sleep(*pause_between)

    finally:
        driver.quit()

    df = pd.DataFrame([asdict(r) for r in results])
    df = df.rename(
        columns={
            "name": "Название",
            "address": "Адрес",
            "phone": "Телефон",
            "url": "Ссылка",
            "rating": "Рейтинг",
            "reviews_count": "Количество_отзывов",
        }
    )
    df.to_csv(output_path, index=False, encoding="utf-8-sig")
    logger.info(f"Сохранено {len(results)} организаций в {output_path}")
    return output_path


def main():
    arg_parser = argparse.ArgumentParser(description="Парсер организаций с Яндекс.Карт")
    arg_parser.add_argument(
        "--query", required=True, help="Поисковый запрос, например 'магазины Москва'"
    )
    arg_parser.add_argument("--count", type=int, default=20, help="Сколько организаций собрать")
    arg_parser.add_argument("--output", default="results.csv", help="Путь к выходному CSV")
    arg_parser.add_argument(
        "--no-headless", action="store_true", help="Запустить с видимым окном браузера"
    )
    args = arg_parser.parse_args()

    run_parser(
        query=args.query,
        count=args.count,
        headless=not args.no_headless,
        output_path=args.output,
    )


if __name__ == "__main__":
    main()
