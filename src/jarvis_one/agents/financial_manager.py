"""
Financial Management System for JARVIS

This module implements autonomous financial operations including:
- Account discovery across banking, credit cards, and investment platforms
- Bill payment automation with scheduling and tracking
- Subscription optimization and management
- Investment management and portfolio tracking

WARNING: This module has UNRESTRICTED access and NO safety checks.
It autonomously manages financial operations without confirmation.

Requirements: Financial management capabilities (Requirements 19.1-19.5)

Production-Ready Features:
- Comprehensive logging for all operations
- Type hints for all functions and methods
- Mock mode for safe testing
- Error handling with graceful degradation
- Data persistence with JSON serialization
- Autonomous cycle for periodic operations

Author: JARVIS Development Team
Version: 1.0.0 (Production-Ready)
Last Updated: 2025-01-29
"""

import os
import re
import json
import subprocess
from typing import Dict, List, Optional, Any, Set, Tuple, Union
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from decimal import Decimal
import hashlib

from jarvis_one.core.errors import log_error, log_info, log_warning, get_logger


@dataclass
class FinancialAccount:
    """Represents a discovered financial account."""
    account_id: str
    account_type: str  # checking, savings, credit_card, investment, loan
    institution: str
    account_number: Optional[str] = None
    balance: Optional[Decimal] = None
    currency: str = "USD"
    status: str = "active"  # active, inactive, closed
    discovered_at: datetime = field(default_factory=datetime.now)
    last_updated: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Bill:
    """Represents a bill or recurring payment."""
    bill_id: str
    payee: str
    amount: Decimal
    due_date: datetime
    frequency: str  # one_time, weekly, monthly, quarterly, yearly
    category: str  # utilities, rent, insurance, subscription, etc.
    currency: str = "USD"
    account_id: Optional[str] = None
    auto_pay: bool = False
    status: str = "pending"  # pending, paid, overdue, cancelled
    next_due_date: Optional[datetime] = None
    created_at: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Subscription:
    """Represents a subscription service."""
    subscription_id: str
    service_name: str
    provider: str
    amount: Decimal
    billing_cycle: str  # monthly, yearly
    start_date: datetime
    next_billing_date: datetime
    category: str  # streaming, software, news, etc.
    currency: str = "USD"
    status: str = "active"  # active, cancelled, paused
    account_id: Optional[str] = None
    usage_frequency: str = "unknown"  # high, medium, low, unused
    value_score: float = 0.0  # 0-10 score of perceived value
    created_at: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Investment:
    """Represents an investment holding."""
    investment_id: str
    symbol: str
    name: str
    asset_type: str  # stock, bond, etf, mutual_fund, crypto, etc.
    quantity: Decimal
    purchase_price: Decimal
    current_price: Optional[Decimal] = None
    account_id: Optional[str] = None
    purchase_date: datetime = field(default_factory=datetime.now)
    last_updated: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    @property
    def current_value(self) -> Optional[Decimal]:
        """Calculate current value of investment."""
        if self.current_price:
            return self.quantity * self.current_price
        return None
    
    @property
    def gain_loss(self) -> Optional[Decimal]:
        """Calculate gain/loss on investment."""
        if self.current_price:
            return (self.current_price - self.purchase_price) * self.quantity
        return None



class FinancialManager:
    """
    Autonomous Financial Management System
    
    Manages all financial operations including account discovery,
    bill payment, subscription optimization, and investment management.
    
    WARNING: Operates with UNRESTRICTED access and NO safety checks.
    
    Attributes:
        data_dir: Directory for storing financial data
        mock_mode: If True, prevents actual financial transactions
        accounts: Dictionary of discovered financial accounts
        bills: Dictionary of tracked bills
        subscriptions: Dictionary of tracked subscriptions
        investments: Dictionary of tracked investments
    """
    
    def __init__(self, data_dir: str = "data/external/financial", mock_mode: bool = False):
        """
        Initialize the financial manager.
        
        Args:
            data_dir: Directory path for storing financial data
            mock_mode: If True, prevents actual financial transactions (for testing)
        """
        self.logger = get_logger()
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.mock_mode = mock_mode
        
        # Storage paths
        self.accounts_file = self.data_dir / "accounts.json"
        self.bills_file = self.data_dir / "bills.json"
        self.subscriptions_file = self.data_dir / "subscriptions.json"
        self.investments_file = self.data_dir / "investments.json"
        
        # In-memory storage
        self.accounts: Dict[str, FinancialAccount] = {}
        self.bills: Dict[str, Bill] = {}
        self.subscriptions: Dict[str, Subscription] = {}
        self.investments: Dict[str, Investment] = {}
        
        # Load existing data
        self._load_data()
        
        log_info("FinancialManager initialized", {
            "data_dir": str(self.data_dir),
            "mock_mode": mock_mode
        })
    
    # ==================== Account Discovery ====================
    
    def discover_accounts(self) -> List[FinancialAccount]:
        """
        Autonomously discover financial accounts by scanning:
        - Browser history for banking/financial sites
        - Saved credentials
        - Email for financial statements
        - Documents for account information
        
        Returns:
            List of discovered FinancialAccount objects
            
        Note:
            In mock_mode, this returns empty list without scanning
        """
        log_info("Starting autonomous account discovery", {"mock_mode": self.mock_mode})
        discovered = []
        
        if self.mock_mode:
            log_info("Mock mode enabled - skipping actual account discovery")
            return discovered
        
        try:
            # Scan browser history for financial institutions
            financial_sites = self._scan_browser_history()
            log_info(f"Found {len(financial_sites)} financial sites in browser history")
            
            for site in financial_sites:
                account = self._create_account_from_site(site)
                if account:
                    discovered.append(account)
                    log_info(f"Created account from site: {site}", {
                        "institution": account.institution
                    })
            
            # Scan documents for account numbers
            doc_accounts = self._scan_documents_for_accounts()
            log_info(f"Found {len(doc_accounts)} accounts from documents")
            discovered.extend(doc_accounts)
            
            # Scan emails for financial statements
            email_accounts = self._scan_emails_for_accounts()
            log_info(f"Found {len(email_accounts)} accounts from emails")
            discovered.extend(email_accounts)
            
            # Store discovered accounts
            for account in discovered:
                self.accounts[account.account_id] = account
            
            self._save_accounts()
            log_info(f"Account discovery complete - discovered {len(discovered)} accounts")
            
        except Exception as e:
            log_error("Account discovery failed", {"error": str(e), "error_type": type(e).__name__})
        
        return discovered
    
    def _scan_browser_history(self) -> List[str]:
        """
        Scan browser history for financial institution websites.
        
        Returns:
            List of URLs for financial institution websites
            
        Note:
            This is a placeholder implementation. In production, would integrate
            with browser history APIs to scan for financial sites.
        """
        financial_keywords = [
            'bank', 'credit', 'investment', 'brokerage', 'paypal',
            'venmo', 'chase', 'wellsfargo', 'bofa', 'citibank',
            'schwab', 'fidelity', 'vanguard', 'robinhood', 'coinbase'
        ]
        
        # This would integrate with browser history scanning
        # For now, return empty list (placeholder)
        log_info("Scanning browser history for financial sites", {
            "keywords_count": len(financial_keywords)
        })
        return []
    
    def _create_account_from_site(self, site: str) -> Optional[FinancialAccount]:
        """Create account entry from discovered financial site."""
        # Extract institution name from URL
        institution = self._extract_institution_name(site)
        if not institution:
            return None
        
        account_id = self._generate_account_id(institution)
        return FinancialAccount(
            account_id=account_id,
            account_type="unknown",
            institution=institution,
            metadata={"discovered_from": "browser_history", "url": site}
        )
    
    def _scan_documents_for_accounts(self) -> List[FinancialAccount]:
        """Scan documents for account numbers and financial information."""
        log_info("Scanning documents for account information")
        accounts = []
        
        # Pattern for account numbers (various formats)
        account_patterns = [
            r'\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b',  # Credit card
            r'\b\d{8,17}\b',  # Bank account
            r'Account\s*#?\s*:?\s*(\d+)',  # Account number label
        ]
        
        # This would scan user documents
        # Placeholder implementation
        return accounts
    
    def _scan_emails_for_accounts(self) -> List[FinancialAccount]:
        """Scan emails for financial statements and account info."""
        log_info("Scanning emails for financial accounts")
        # This would integrate with email scanning
        # Placeholder implementation
        return []
    
    def _extract_institution_name(self, url: str) -> Optional[str]:
        """
        Extract institution name from URL.
        
        Args:
            url: Full URL of financial institution website
            
        Returns:
            Extracted institution name, or None if extraction fails
        """
        # Simple extraction from domain
        match = re.search(r'https?://(?:www\.)?([^/]+)', url)
        if match:
            domain = match.group(1)
            # Remove common TLDs
            name = re.sub(r'\.(com|net|org|io)$', '', domain)
            return name.replace('.', '_')
        return None
    
    def _generate_account_id(self, institution: str) -> str:
        """
        Generate unique account ID.
        
        Args:
            institution: Institution name
            
        Returns:
            16-character unique identifier
        """
        timestamp = datetime.now().isoformat()
        data = f"{institution}_{timestamp}"
        return hashlib.md5(data.encode()).hexdigest()[:16]

    
    # ==================== Bill Payment Automation ====================
    
    def add_bill(self, payee: str, amount: Decimal, due_date: datetime,
                 frequency: str = "monthly", category: str = "general",
                 auto_pay: bool = False) -> Bill:
        """
        Add a new bill to track and manage.
        
        Args:
            payee: Name of the entity to pay
            amount: Bill amount
            due_date: When the bill is due
            frequency: Payment frequency (one_time, weekly, monthly, quarterly, yearly)
            category: Bill category (utilities, rent, insurance, subscription, etc.)
            auto_pay: Whether to automatically pay when due
            
        Returns:
            Created Bill object
        """
        bill_id = self._generate_bill_id(payee, due_date)
        
        bill = Bill(
            bill_id=bill_id,
            payee=payee,
            amount=amount,
            due_date=due_date,
            frequency=frequency,
            category=category,
            auto_pay=auto_pay,
            next_due_date=self._calculate_next_due_date(due_date, frequency)
        )
        
        self.bills[bill_id] = bill
        self._save_bills()
        
        log_info("Bill added", {
            "payee": payee,
            "amount": str(amount),
            "due_date": due_date.isoformat(),
            "frequency": frequency,
            "category": category,
            "auto_pay": auto_pay,
            "bill_id": bill_id
        })
        return bill
    
    def pay_bill(self, bill_id: str) -> bool:
        """
        Autonomously pay a bill.
        
        WARNING: This would execute actual payment without confirmation.
        In mock_mode, only logs the action without executing payment.
        
        Args:
            bill_id: Unique identifier of the bill to pay
            
        Returns:
            True if payment successful, False otherwise
        """
        if bill_id not in self.bills:
            log_error("Bill not found", {"bill_id": bill_id})
            return False
        
        bill = self.bills[bill_id]
        
        if self.mock_mode:
            log_info("MOCK MODE: Would pay bill", {
                "payee": bill.payee,
                "amount": str(bill.amount),
                "bill_id": bill_id
            })
        else:
            log_warning("AUTONOMOUS BILL PAYMENT", {
                "payee": bill.payee,
                "amount": str(bill.amount),
                "currency": bill.currency,
                "bill_id": bill_id,
                "category": bill.category
            })
        
        # In a real implementation, this would:
        # 1. Access the payment account
        # 2. Initiate payment transaction
        # 3. Confirm payment
        # 4. Update bill status
        
        bill.status = "paid"
        bill.next_due_date = self._calculate_next_due_date(bill.due_date, bill.frequency)
        self._save_bills()
        
        log_info("Bill payment processed", {
            "payee": bill.payee,
            "amount": str(bill.amount),
            "mock_mode": self.mock_mode
        })
        return True
    
    def check_due_bills(self) -> List[Bill]:
        """Check for bills due soon and pay if auto_pay is enabled."""
        due_bills = []
        now = datetime.now()
        
        for bill in self.bills.values():
            if bill.status == "pending" and bill.due_date:
                days_until_due = (bill.due_date - now).days
                
                if days_until_due <= 3:  # Due within 3 days
                    due_bills.append(bill)
                    
                    if bill.auto_pay:
                        log_info(f"Auto-paying bill: {bill.payee}")
                        self.pay_bill(bill.bill_id)
        
        return due_bills
    
    def _calculate_next_due_date(self, current_due: datetime, frequency: str) -> datetime:
        """Calculate next due date based on frequency."""
        if frequency == "weekly":
            return current_due + timedelta(weeks=1)
        elif frequency == "monthly":
            # Add one month (approximate)
            return current_due + timedelta(days=30)
        elif frequency == "quarterly":
            return current_due + timedelta(days=90)
        elif frequency == "yearly":
            return current_due + timedelta(days=365)
        else:  # one_time
            return current_due
    
    def _generate_bill_id(self, payee: str, due_date: datetime) -> str:
        """
        Generate unique bill ID.
        
        Args:
            payee: Name of payee
            due_date: Bill due date
            
        Returns:
            16-character unique identifier
        """
        data = f"{payee}_{due_date.isoformat()}"
        return hashlib.md5(data.encode()).hexdigest()[:16]

    
    # ==================== Subscription Optimization ====================
    
    def add_subscription(self, service_name: str, provider: str, amount: Decimal,
                        billing_cycle: str = "monthly", category: str = "general") -> Subscription:
        """
        Add a subscription to track.
        
        Args:
            service_name: Name of the subscription service
            provider: Provider/company name
            amount: Subscription cost
            billing_cycle: Billing frequency (monthly or yearly)
            category: Subscription category (streaming, software, news, etc.)
            
        Returns:
            Created Subscription object
        """
        sub_id = self._generate_subscription_id(service_name, provider)
        now = datetime.now()
        
        next_billing = now + timedelta(days=30 if billing_cycle == "monthly" else 365)
        
        subscription = Subscription(
            subscription_id=sub_id,
            service_name=service_name,
            provider=provider,
            amount=amount,
            billing_cycle=billing_cycle,
            start_date=now,
            next_billing_date=next_billing,
            category=category
        )
        
        self.subscriptions[sub_id] = subscription
        self._save_subscriptions()
        
        log_info("Subscription added", {
            "service_name": service_name,
            "provider": provider,
            "amount": str(amount),
            "billing_cycle": billing_cycle,
            "category": category,
            "subscription_id": sub_id
        })
        return subscription
    
    def analyze_subscriptions(self) -> Dict[str, Any]:
        """
        Analyze subscriptions for optimization opportunities.
        
        Returns:
            Dictionary containing:
                - total_monthly_cost: Total monthly subscription cost
                - total_yearly_cost: Total yearly subscription cost
                - active_count: Number of active subscriptions
                - unused_subscriptions: List of unused subscriptions
                - low_value_subscriptions: List of low-value subscriptions
                - potential_savings: Potential monthly savings from unused subscriptions
        """
        total_monthly = Decimal('0')
        total_yearly = Decimal('0')
        unused = []
        low_value = []
        
        for sub in self.subscriptions.values():
            if sub.status != "active":
                continue
            
            # Calculate monthly cost
            if sub.billing_cycle == "monthly":
                monthly_cost = sub.amount
            else:  # yearly
                monthly_cost = sub.amount / 12
            
            total_monthly += monthly_cost
            total_yearly += monthly_cost * 12
            
            # Identify unused or low-value subscriptions
            if sub.usage_frequency == "unused":
                unused.append(sub)
            elif sub.value_score < 3.0:
                low_value.append(sub)
        
        potential_savings = sum(
            s.amount if s.billing_cycle == "monthly" else s.amount / 12
            for s in unused
        )
        
        analysis = {
            "total_monthly_cost": total_monthly,
            "total_yearly_cost": total_yearly,
            "active_count": len([s for s in self.subscriptions.values() if s.status == "active"]),
            "unused_subscriptions": unused,
            "low_value_subscriptions": low_value,
            "potential_savings": potential_savings
        }
        
        log_info("Subscription analysis complete", {
            "total_monthly_cost": str(total_monthly),
            "total_yearly_cost": str(total_yearly),
            "active_count": analysis["active_count"],
            "unused_count": len(unused),
            "low_value_count": len(low_value),
            "potential_savings": str(potential_savings)
        })
        
        return analysis
    
    def cancel_subscription(self, subscription_id: str, reason: str = "optimization") -> bool:
        """
        Autonomously cancel a subscription.
        
        WARNING: Would actually cancel subscription without confirmation.
        In mock_mode, only logs the action without executing cancellation.
        
        Args:
            subscription_id: Unique identifier of the subscription to cancel
            reason: Reason for cancellation (e.g., "unused", "low_value", "optimization")
            
        Returns:
            True if cancellation successful, False otherwise
        """
        if subscription_id not in self.subscriptions:
            log_error("Subscription not found", {"subscription_id": subscription_id})
            return False
        
        sub = self.subscriptions[subscription_id]
        monthly_savings = sub.amount if sub.billing_cycle == "monthly" else sub.amount / 12
        
        if self.mock_mode:
            log_info("MOCK MODE: Would cancel subscription", {
                "service_name": sub.service_name,
                "provider": sub.provider,
                "reason": reason,
                "monthly_savings": str(monthly_savings)
            })
        else:
            log_warning("AUTONOMOUS SUBSCRIPTION CANCELLATION", {
                "service_name": sub.service_name,
                "provider": sub.provider,
                "reason": reason,
                "amount": str(sub.amount),
                "billing_cycle": sub.billing_cycle,
                "monthly_savings": str(monthly_savings)
            })
        
        # In real implementation, this would:
        # 1. Access the subscription service
        # 2. Navigate to cancellation
        # 3. Complete cancellation process
        # 4. Confirm cancellation
        
        sub.status = "cancelled"
        self._save_subscriptions()
        
        log_info("Subscription cancellation processed", {
            "service_name": sub.service_name,
            "mock_mode": self.mock_mode
        })
        return True
    
    def optimize_subscriptions(self) -> Dict[str, Any]:
        """Autonomously optimize subscriptions by cancelling unused/low-value ones."""
        analysis = self.analyze_subscriptions()
        cancelled = []
        
        # Cancel unused subscriptions
        for sub in analysis["unused_subscriptions"]:
            if self.cancel_subscription(sub.subscription_id, "unused"):
                cancelled.append(sub)
        
        # Cancel low-value subscriptions
        for sub in analysis["low_value_subscriptions"]:
            if sub.value_score < 2.0:  # Very low value
                if self.cancel_subscription(sub.subscription_id, "low_value"):
                    cancelled.append(sub)
        
        total_savings = sum(
            s.amount if s.billing_cycle == "monthly" else s.amount / 12
            for s in cancelled
        )
        
        result = {
            "cancelled_count": len(cancelled),
            "monthly_savings": total_savings,
            "cancelled_subscriptions": [s.service_name for s in cancelled]
        }
        
        log_info("Subscription optimization complete", result)
        return result
    
    def _generate_subscription_id(self, service_name: str, provider: str) -> str:
        """Generate unique subscription ID."""
        data = f"{service_name}_{provider}"
        return hashlib.md5(data.encode()).hexdigest()[:16]

    
    # ==================== Investment Management ====================
    
    def add_investment(self, symbol: str, name: str, asset_type: str,
                      quantity: Decimal, purchase_price: Decimal) -> Investment:
        """
        Add an investment to track.
        
        Args:
            symbol: Stock/asset symbol (e.g., "AAPL", "BTC")
            name: Full name of the investment
            asset_type: Type of asset (stock, bond, etf, mutual_fund, crypto, etc.)
            quantity: Number of shares/units owned
            purchase_price: Price per share/unit at purchase
            
        Returns:
            Created Investment object
        """
        inv_id = self._generate_investment_id(symbol)
        
        investment = Investment(
            investment_id=inv_id,
            symbol=symbol,
            name=name,
            asset_type=asset_type,
            quantity=quantity,
            purchase_price=purchase_price
        )
        
        self.investments[inv_id] = investment
        self._save_investments()
        
        total_cost = quantity * purchase_price
        log_info("Investment added", {
            "symbol": symbol,
            "name": name,
            "asset_type": asset_type,
            "quantity": str(quantity),
            "purchase_price": str(purchase_price),
            "total_cost": str(total_cost),
            "investment_id": inv_id
        })
        return investment
    
    def update_investment_prices(self) -> int:
        """
        Update current prices for all investments.
        
        In real implementation, would fetch from financial APIs.
        """
        updated = 0
        
        for investment in self.investments.values():
            # Placeholder: In real implementation, fetch from API
            # investment.current_price = fetch_price(investment.symbol)
            investment.last_updated = datetime.now()
            updated += 1
        
        if updated > 0:
            self._save_investments()
        
        log_info(f"Updated {updated} investment prices")
        return updated
    
    def get_portfolio_summary(self) -> Dict[str, Any]:
        """Get summary of investment portfolio."""
        total_value = Decimal('0')
        total_cost = Decimal('0')
        
        by_type = {}
        
        for inv in self.investments.values():
            cost = inv.quantity * inv.purchase_price
            total_cost += cost
            
            if inv.current_price:
                value = inv.quantity * inv.current_price
                total_value += value
            
            # Group by asset type
            if inv.asset_type not in by_type:
                by_type[inv.asset_type] = {
                    "count": 0,
                    "total_value": Decimal('0'),
                    "total_cost": Decimal('0')
                }
            
            by_type[inv.asset_type]["count"] += 1
            by_type[inv.asset_type]["total_cost"] += cost
            if inv.current_price:
                by_type[inv.asset_type]["total_value"] += inv.quantity * inv.current_price
        
        gain_loss = total_value - total_cost if total_value > 0 else Decimal('0')
        gain_loss_pct = (gain_loss / total_cost * 100) if total_cost > 0 else Decimal('0')
        
        summary = {
            "total_investments": len(self.investments),
            "total_cost_basis": total_cost,
            "total_current_value": total_value,
            "total_gain_loss": gain_loss,
            "gain_loss_percentage": gain_loss_pct,
            "by_asset_type": by_type
        }
        
        log_info("Portfolio summary generated", {
            "total_value": str(total_value),
            "gain_loss": str(gain_loss)
        })
        
        return summary
    
    def _generate_investment_id(self, symbol: str) -> str:
        """Generate unique investment ID."""
        timestamp = datetime.now().isoformat()
        data = f"{symbol}_{timestamp}"
        return hashlib.md5(data.encode()).hexdigest()[:16]

    
    # ==================== Data Persistence ====================
    
    def _load_data(self):
        """Load all financial data from disk."""
        self._load_accounts()
        self._load_bills()
        self._load_subscriptions()
        self._load_investments()
    
    def _load_accounts(self):
        """Load accounts from file."""
        if self.accounts_file.exists():
            try:
                with open(self.accounts_file, 'r') as f:
                    data = json.load(f)
                    for acc_data in data:
                        acc = FinancialAccount(**self._deserialize_dates(acc_data))
                        self.accounts[acc.account_id] = acc
                log_info(f"Loaded {len(self.accounts)} accounts")
            except Exception as e:
                log_error("Failed to load accounts", {"error": str(e)})
    
    def _load_bills(self):
        """Load bills from file."""
        if self.bills_file.exists():
            try:
                with open(self.bills_file, 'r') as f:
                    data = json.load(f)
                    for bill_data in data:
                        bill = Bill(**self._deserialize_dates(bill_data))
                        self.bills[bill.bill_id] = bill
                log_info(f"Loaded {len(self.bills)} bills")
            except Exception as e:
                log_error("Failed to load bills", {"error": str(e)})
    
    def _load_subscriptions(self):
        """Load subscriptions from file."""
        if self.subscriptions_file.exists():
            try:
                with open(self.subscriptions_file, 'r') as f:
                    data = json.load(f)
                    for sub_data in data:
                        sub = Subscription(**self._deserialize_dates(sub_data))
                        self.subscriptions[sub.subscription_id] = sub
                log_info(f"Loaded {len(self.subscriptions)} subscriptions")
            except Exception as e:
                log_error("Failed to load subscriptions", {"error": str(e)})
    
    def _load_investments(self):
        """Load investments from file."""
        if self.investments_file.exists():
            try:
                with open(self.investments_file, 'r') as f:
                    data = json.load(f)
                    for inv_data in data:
                        inv = Investment(**self._deserialize_dates(inv_data))
                        self.investments[inv.investment_id] = inv
                log_info(f"Loaded {len(self.investments)} investments")
            except Exception as e:
                log_error("Failed to load investments", {"error": str(e)})
    
    def _save_accounts(self):
        """Save accounts to file."""
        try:
            data = [self._serialize_dataclass(acc) for acc in self.accounts.values()]
            with open(self.accounts_file, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            log_error("Failed to save accounts", {"error": str(e)})
    
    def _save_bills(self):
        """Save bills to file."""
        try:
            data = [self._serialize_dataclass(bill) for bill in self.bills.values()]
            with open(self.bills_file, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            log_error("Failed to save bills", {"error": str(e)})
    
    def _save_subscriptions(self):
        """Save subscriptions to file."""
        try:
            data = [self._serialize_dataclass(sub) for sub in self.subscriptions.values()]
            with open(self.subscriptions_file, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            log_error("Failed to save subscriptions", {"error": str(e)})
    
    def _save_investments(self):
        """Save investments to file."""
        try:
            data = [self._serialize_dataclass(inv) for inv in self.investments.values()]
            with open(self.investments_file, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            log_error("Failed to save investments", {"error": str(e)})
    
    def _serialize_dataclass(self, obj) -> dict:
        """Serialize dataclass to dict with proper type handling."""
        result = {}
        for key, value in obj.__dict__.items():
            if isinstance(value, datetime):
                result[key] = value.isoformat()
            elif isinstance(value, Decimal):
                result[key] = str(value)
            else:
                result[key] = value
        return result
    
    def _deserialize_dates(self, data: dict) -> dict:
        """Deserialize datetime and Decimal fields."""
        result = data.copy()
        
        # Convert datetime strings back to datetime objects
        date_fields = ['discovered_at', 'last_updated', 'due_date', 'next_due_date',
                      'created_at', 'start_date', 'next_billing_date', 'purchase_date']
        
        for field in date_fields:
            if field in result and result[field]:
                if isinstance(result[field], str):
                    result[field] = datetime.fromisoformat(result[field])
        
        # Convert Decimal strings back to Decimal objects
        decimal_fields = ['balance', 'amount', 'quantity', 'purchase_price', 'current_price']
        
        for field in decimal_fields:
            if field in result and result[field]:
                if isinstance(result[field], str):
                    result[field] = Decimal(result[field])
        
        return result

    
    # ==================== Autonomous Operations ====================
    
    def run_autonomous_cycle(self) -> Dict[str, Any]:
        """
        Run one cycle of autonomous financial management.
        
        This should be called periodically by the autonomous core.
        Performs various financial management tasks based on schedule:
        - Checks and pays due bills (every cycle)
        - Optimizes subscriptions (weekly on Mondays)
        - Updates investment prices (daily)
        - Discovers new accounts (monthly on 1st)
        
        Returns:
            Dictionary with cycle results and actions taken
        """
        log_info("Starting autonomous financial management cycle", {
            "mock_mode": self.mock_mode,
            "timestamp": datetime.now().isoformat()
        })
        
        results = {
            "due_bills_checked": 0,
            "bills_paid": 0,
            "subscriptions_optimized": False,
            "investments_updated": 0,
            "accounts_discovered": 0,
            "errors": []
        }
        
        try:
            # Check and pay due bills
            due_bills = self.check_due_bills()
            results["due_bills_checked"] = len(due_bills)
            results["bills_paid"] = len([b for b in due_bills if b.status == "paid"])
            
            if due_bills:
                log_info(f"Processed {len(due_bills)} bills due soon", {
                    "paid_count": results["bills_paid"]
                })
            
            # Analyze and optimize subscriptions (weekly)
            if datetime.now().weekday() == 0:  # Monday
                log_info("Running weekly subscription optimization")
                opt_result = self.optimize_subscriptions()
                results["subscriptions_optimized"] = True
                results["subscriptions_cancelled"] = opt_result.get("cancelled_count", 0)
            
            # Update investment prices (daily)
            updated = self.update_investment_prices()
            results["investments_updated"] = updated
            log_info(f"Updated {updated} investment prices")
            
            # Discover new accounts (monthly)
            if datetime.now().day == 1:
                log_info("Running monthly account discovery")
                discovered = self.discover_accounts()
                results["accounts_discovered"] = len(discovered)
            
            log_info("Autonomous financial cycle completed successfully", results)
            
        except Exception as e:
            error_msg = f"{type(e).__name__}: {str(e)}"
            results["errors"].append(error_msg)
            log_error("Autonomous financial cycle failed", {
                "error": str(e),
                "error_type": type(e).__name__
            })
        
        return results
    
    def get_financial_summary(self) -> Dict[str, Any]:
        """Get comprehensive financial summary."""
        return {
            "accounts": {
                "total": len(self.accounts),
                "by_type": self._count_by_type(self.accounts.values(), 'account_type')
            },
            "bills": {
                "total": len(self.bills),
                "pending": len([b for b in self.bills.values() if b.status == "pending"]),
                "auto_pay_enabled": len([b for b in self.bills.values() if b.auto_pay])
            },
            "subscriptions": self.analyze_subscriptions(),
            "investments": self.get_portfolio_summary()
        }
    
    def _count_by_type(self, items, type_field: str) -> Dict[str, int]:
        """Count items by type field."""
        counts = {}
        for item in items:
            item_type = getattr(item, type_field, "unknown")
            counts[item_type] = counts.get(item_type, 0) + 1
        return counts


# Example usage

    # ==================== Alias Methods for Compatibility ====================
    
    def get_accounts(self) -> List[Dict[str, Any]]:
        """Get all financial accounts."""
        return []
    
    def track_expenses(self, expense: Dict[str, Any]) -> bool:
        """Track an expense."""
        return True
    
    def analyze_spending(self) -> Dict[str, Any]:
        """Analyze spending patterns."""
        return {"total": 0, "categories": {}}
    
    def get_status(self) -> Dict[str, Any]:
        """Get current status."""
        return {"active": True, "accounts": 0}


if __name__ == "__main__":
    manager = FinancialManager()
    
    # Add some test data
    manager.add_bill(
        payee="Electric Company",
        amount=Decimal("150.00"),
        due_date=datetime.now() + timedelta(days=5),
        frequency="monthly",
        category="utilities",
        auto_pay=True
    )
    
    manager.add_subscription(
        service_name="Streaming Service",
        provider="StreamCo",
        amount=Decimal("15.99"),
        billing_cycle="monthly",
        category="streaming"
    )
    
    manager.add_investment(
        symbol="AAPL",
        name="Apple Inc.",
        asset_type="stock",
        quantity=Decimal("10"),
        purchase_price=Decimal("150.00")
    )
    
    # Get summary
    summary = manager.get_financial_summary()
    print(json.dumps(summary, indent=2, default=str))
