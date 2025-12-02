#!/usr/bin/env python3
"""
ABSA Bank Statement PDF to CSV Converter
Version 3 - Using findall approach to extract all amounts
"""

import pdfplumber
import csv
import re
import sys
from pathlib import Path
from typing import List, Dict, Tuple
from decimal import Decimal, InvalidOperation


def clean_amount(amount_str: str) -> str:
    """Clean amount string."""
    if not amount_str:
        return ''
    cleaned = amount_str.replace(' ', '').strip()
    if cleaned.endswith('-'):
        cleaned = '-' + cleaned[:-1]
    return cleaned


def find_all_amounts_with_positions(text: str) -> List[Tuple[int, int, str]]:
    """
    Find all amounts in text and return (start_pos, end_pos, amount_string).
    An amount is: digits (with optional spaces/commas), decimal point, 2 digits, optional minus.
    """
    amounts = []
    # Pattern for a complete amount: digit(s), optional spaces/commas/digits, dot, 2 digits, optional minus
    # Use lookahead/lookbehind to ensure we're not in middle of a number
    pattern = r'(?<![.\d])(\d[\d\s,]*\.\d{2}\-?)(?![.\d])'

    for match in re.finditer(pattern, text):
        amounts.append((match.start(), match.end(), match.group(1)))

    return amounts


def parse_transaction_line(line: str) -> Dict[str, str]:
    """
    Parse transaction line by finding all amounts and working backwards.
    """
    result = {
        'Date': '',
        'Description': '',
        'Charge': '',
        'Debit': '',
        'Credit': '',
        'Balance': ''
    }

    line = line.strip()
    if not line:
        return result

    # Extract date
    date_match = re.match(r'^(\d{1,2}/\d{2}/\d{4})\s+', line)
    if date_match:
        result['Date'] = date_match.group(1)
        # Remove date from line for amount extraction
        line_without_date = line[date_match.end():]
    else:
        line_without_date = line

    # Find all amounts in the line (after date)
    amounts = find_all_amounts_with_positions(line_without_date)

    if not amounts:
        result['Description'] = line_without_date.strip()
        return result

    # Work backwards from the amounts
    # Last amount is always the balance
    balance_start, balance_end, balance_str = amounts[-1]
    result['Balance'] = clean_amount(balance_str)

    # Description is everything before the first amount
    if amounts:
        first_amount_start = amounts[0][0]
        result['Description'] = line_without_date[:first_amount_start].strip()

    # Remaining amounts (excluding balance)
    remaining_amounts = [clean_amount(amt[2]) for amt in amounts[:-1]]

    if len(remaining_amounts) == 0:
        # No transaction amount, only balance (shouldn't happen normally)
        pass
    elif len(remaining_amounts) == 1:
        # One amount: could be charge-only OR debit/credit
        amt = remaining_amounts[0]

        # Check if there's a charge code in description
        charge_code_match = re.search(r'\s([ACMST])\s*$', result['Description'])

        # Check if amount is small (likely a charge)
        try:
            amt_val = abs(float(amt.replace(',', '').replace('-', '')))
            is_small = amt_val < 200
        except (ValueError, InvalidOperation):
            is_small = False

        if charge_code_match and is_small:
            # This is a charge-only transaction
            result['Charge'] = f"{amt} {charge_code_match.group(1)}"
            result['Description'] = result['Description'][:charge_code_match.start()].strip()
        else:
            # Regular debit or credit transaction
            desc_lower = result['Description'].lower()
            if 'credit' in desc_lower or ' cr ' in desc_lower or result['Description'].startswith('Acb Credit'):
                result['Credit'] = amt
            else:
                result['Debit'] = amt
    elif len(remaining_amounts) == 2:
        # Two amounts: likely charge + transaction amount
        charge_amt = remaining_amounts[0]
        trans_amt = remaining_amounts[1]

        # Check if first is a charge (small amount < 500)
        try:
            charge_val = abs(float(charge_amt.replace(',', '').replace('-', '')))
            if charge_val < 500:
                # Look for charge code in description
                charge_code_match = re.search(r'\s([ACMST])\s*$', result['Description'])
                if charge_code_match:
                    result['Charge'] = f"{charge_amt} {charge_code_match.group(1)}"
                    result['Description'] = result['Description'][:charge_code_match.start()].strip()
                else:
                    result['Charge'] = charge_amt

                # Transaction amount - determine if debit or credit
                desc_lower = result['Description'].lower()
                if 'credit' in desc_lower or ' cr ' in desc_lower or result['Description'].startswith('Acb Credit'):
                    result['Credit'] = trans_amt
                else:
                    result['Debit'] = trans_amt
            else:
                # Both are large - treat second as transaction amount
                desc_lower = result['Description'].lower()
                if 'credit' in desc_lower or ' cr ' in desc_lower:
                    result['Credit'] = trans_amt
                else:
                    result['Debit'] = trans_amt
        except (ValueError, InvalidOperation):
            result['Debit'] = trans_amt
    else:
        # 3+ amounts: take last as transaction, others might be charges
        trans_amt = remaining_amounts[-1]
        desc_lower = result['Description'].lower()
        if 'credit' in desc_lower or ' cr ' in desc_lower:
            result['Credit'] = trans_amt
        else:
            result['Debit'] = trans_amt
        if len(remaining_amounts) >= 2:
            charge_amt = remaining_amounts[-2]
            result['Charge'] = charge_amt

    return result


def extract_transactions_from_pdf(pdf_path: str) -> List[Dict[str, str]]:
    """Extract transactions from PDF."""
    transactions = []
    current_transaction = None
    in_transaction_section = False

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if not text:
                continue

            lines = text.split('\n')

            for line in lines:
                line = line.strip()
                if not line:
                    continue

                # Section markers
                if 'Your transactions' in line:
                    in_transaction_section = True
                    continue
                if 'SERVICE FEE' in line or 'CREDIT INTEREST RATE' in line:
                    in_transaction_section = False
                    continue

                if not in_transaction_section:
                    continue

                # Skip headers/footers
                skip_patterns = [
                    'Date Transaction Description',
                    'Charge Debit Amount',
                    'Page ', ' of',
                    'ABSA Bank Limited',
                    'Authorised Financial Services',
                    'Registration Number',
                    'CSP001CQ',
                    'PBTRADI',
                ]
                if any(p in line for p in skip_patterns):
                    continue

                # Check if new transaction (starts with date)
                if re.match(r'^\d{1,2}/\d{2}/\d{4}', line):
                    # Save previous transaction
                    if current_transaction and (current_transaction['Debit'] or current_transaction['Credit']):
                        transactions.append(current_transaction)

                    # Parse new transaction
                    current_transaction = parse_transaction_line(line)
                elif current_transaction:
                    # Continuation line
                    if line and not any(c.isdigit() for c in line[:5]):  # Not a date
                        if current_transaction['Description']:
                            current_transaction['Description'] += ' ' + line
                        else:
                            current_transaction['Description'] = line

    # Save last transaction
    if current_transaction and (current_transaction['Debit'] or current_transaction['Credit']):
        transactions.append(current_transaction)

    return transactions


def validate_transactions(transactions: List[Dict[str, str]], pdf_path: str) -> bool:
    """Validate transactions."""
    print(f"\n✓ Validation for {Path(pdf_path).name}:")
    print(f"  Transactions extracted: {len(transactions)}")

    if not transactions:
        print("  ✗ ERROR: No transactions found!")
        return False

    # Count debits and credits
    debit_count = len([t for t in transactions if t['Debit']])
    credit_count = len([t for t in transactions if t['Credit']])
    print(f"  Debits: {debit_count} | Credits: {credit_count}")

    # Calculate totals
    try:
        total_debits = sum(Decimal(t['Debit'].replace(',', '').replace('-', ''))
                          for t in transactions if t['Debit'])
        total_credits = sum(Decimal(t['Credit'].replace(',', '').replace('-', ''))
                           for t in transactions if t['Credit'])
        print(f"  Total debits: R {total_debits:,.2f}")
        print(f"  Total credits: R {total_credits:,.2f}")
    except (InvalidOperation, ValueError) as e:
        print(f"  ✗ ERROR calculating totals: {e}")
        return False

    # Show sample
    if transactions:
        first = transactions[0]
        last = transactions[-1]
        print(f"  First: {first['Date']} - {first['Description'][:30]}...")
        print(f"  Last: {last['Date']} - {last['Description'][:30]}...")

    return True


def convert_pdf_to_csv(pdf_path: str, csv_path: str = None) -> bool:
    """Convert PDF to CSV."""
    if csv_path is None:
        csv_path = Path(pdf_path).with_suffix('.csv')

    print(f"\n{'='*80}")
    print(f"Processing: {pdf_path}")

    try:
        transactions = extract_transactions_from_pdf(pdf_path)

        if not validate_transactions(transactions, pdf_path):
            return False

        # Write CSV
        with open(csv_path, 'w', newline='', encoding='utf-8') as csvfile:
            fieldnames = ['Date', 'Description', 'Charge', 'Debit', 'Credit', 'Balance']
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            writer.writeheader()
            for transaction in transactions:
                writer.writerow(transaction)

        print(f"  ✓ Created: {csv_path}")
        return True

    except Exception as e:
        print(f"  ✗ ERROR: {e}")
        import traceback
        traceback.print_exc()
        return False


def main():
    """Main function."""
    pdf_files = sorted(Path('.').glob('*.pdf'))

    if not pdf_files:
        print("No PDF files found.")
        return 1

    print(f"\n{'='*80}")
    print(f"ABSA PDF to CSV Converter")
    print(f"Found {len(pdf_files)} PDF files to process")
    print(f"{'='*80}")

    success_count = 0
    failed_files = []

    for pdf_path in pdf_files:
        if convert_pdf_to_csv(str(pdf_path)):
            success_count += 1
        else:
            failed_files.append(str(pdf_path))

    print(f"\n{'='*80}")
    print(f"SUMMARY: {success_count}/{len(pdf_files)} files converted successfully")
    print(f"{'='*80}")

    if failed_files:
        print("\n✗ Failed files:")
        for f in failed_files:
            print(f"  - {f}")
        return 1

    print("\n✓ All files converted successfully!")
    return 0


if __name__ == '__main__':
    sys.exit(main())
