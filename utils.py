import requests
import re
import time
from bs4 import BeautifulSoup
from datetime import datetime

# Create a session for better connection management
session = requests.Session()

def fetch_price(url: str):
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Connection": "keep-alive",
        }
        
        # Add a small delay to avoid being blocked
        time.sleep(2)
        
        response = session.get(url, headers=headers, timeout=10)
        print(f"Status Code for {url}: {response.status_code}")
        
        if response.status_code != 200:
            print(f"Failed to fetch {url}: Status {response.status_code}")
            return None

        soup = BeautifulSoup(response.text, "html.parser")
        
        # ---- Amazon ----
        if "amazon" in url.lower():
            selectors = [
                "span.a-price-whole",
                "span.a-price.a-text-price.a-size-medium.apexPriceToPay",
                "span.a-price-range",
                "span.a-price.a-text-price",
                "span#priceblock_dealprice",
                "span#priceblock_ourprice",
                "span.a-color-price",
                "span.a-price-offerscreen",
                "span[class*='price']",
                "div[class*='price']",
                "p.a-price"
            ]
            
            for selector in selectors:
                price_elements = soup.select(selector)
                for price_element in price_elements:
                    price_text = price_element.get_text().strip()
                    price_match = re.search(r'[\d,]+\.?\d*', price_text)
                    if price_match:
                        price_value = price_match.group().replace(',', '')
                        try:
                            price = float(price_value)
                            print(f"Found price with selector '{selector}': {price}")
                            return price
                        except ValueError:
                            continue
            
            print("No price found with any selector on Amazon")
            return None

        # ---- Flipkart ----
        if "flipkart" in url.lower():
            selectors = [
                "div._30jeq3",
                "div[class*='_30jeq3']",
                "div._1vC4OE",
                "div[class*='price']",
                "span._2-ut7f",
                "div.Nx9bqj",  
                "div.CxhGGd",  
                "div._30jeq3",  
                "div._16Jk6d",  
                "div._1vC4OE",
                "div._25b18c",
            ]
            
            for selector in selectors:
                price_element = soup.select_one(selector)
                if price_element:
                    price_text = re.sub(r"[^\d.]", "", price_element.get_text())
                    if price_text:
                        try:
                            price = float(price_text)
                            print(f"Found price on Flipkart: {price}")
                            return price
                        except ValueError:
                            continue
            
            print("No price found on Flipkart")
            return None

        return None
        
    except requests.exceptions.RequestException as e:
        print(f"Request error for {url}: {e}")
        return None
    except Exception as e:
        print(f"Unexpected error fetching price for {url}: {e}")
        return None


def check_price_changes(product, db_session):
    """Check for any price changes (drops or increases)"""
    try:
        current_price = fetch_price(product.url)
        
        if current_price is None:
            print(f"Could not fetch price for {product.name}")
            return None
            
        print(f"Product: {product.name}")
        print(f"Current price: {current_price}")
        print(f"Last checked price: {product.last_checked_price}")
        print(f"Desired price: {product.desired_price}")
        
        result = {
            "name": product.name,
            "url": product.url,
            "desired_price": product.desired_price,
            "current_price": current_price,
            "previous_price": product.last_checked_price,
            "reached_target": current_price <= product.desired_price,
            "price_dropped": False,
            "price_increased": False,
            "is_first_check": product.last_checked_price is None
        }
        
        # Check if price dropped from previous check
        if product.last_checked_price is not None:
            if current_price < product.last_checked_price:
                result["price_dropped"] = True
                result["drop_amount"] = product.last_checked_price - current_price
                result["drop_percentage"] = ((product.last_checked_price - current_price) / product.last_checked_price) * 100
                print(f"Price dropped by ₹{result['drop_amount']:.2f} ({result['drop_percentage']:.1f}%)")
            elif current_price > product.last_checked_price:
                result["price_increased"] = True
                result["increase_amount"] = current_price - product.last_checked_price
                result["increase_percentage"] = ((current_price - product.last_checked_price) / product.last_checked_price) * 100
                print(f"Price increased by ₹{result['increase_amount']:.2f} ({result['increase_percentage']:.1f}%)")
        
        # Update the product's last checked price and time
        product.last_checked_price = current_price
        product.last_checked_at = datetime.utcnow()
        db_session.commit()
        
        return result
        
    except Exception as e:
        print(f"Error checking price changes for {product.name}: {e}")
        return None


def batch_check_price_changes(products, db_session, delay=3):
    """Check price changes for multiple products with delay between requests"""
    results = []
    
    for i, product in enumerate(products):
        print(f"\nChecking product {i+1}/{len(products)}: {product.name}")
        
        result = check_price_changes(product, db_session)
        if result:
            results.append(result)
        
        # Add delay between requests (except for the last one)
        if i < len(products) - 1:
            print(f"Waiting {delay} seconds before next request...")
            time.sleep(delay)
    
    return results