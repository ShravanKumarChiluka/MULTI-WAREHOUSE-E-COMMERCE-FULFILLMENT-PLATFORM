import random
from uuid import uuid4

from locust import HttpUser, between, task

DEMO_EMAIL = "admin@rockfort-alpha.example.com"
DEMO_PASSWORD = "RockfortDemoPassword123!"
REGIONS = ["US-EAST", "US-WEST", "EU-WEST", "IN-SOUTH"]


class FulfillmentPlatformUser(HttpUser):
    wait_time = between(0.1, 0.4)

    def on_start(self) -> None:
        self.headers: dict[str, str] = {}
        self.product_ids: list[int] = []

        login_resp = self.client.post(
            "/auth/login",
            json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD},
            headers={"X-Correlation-ID": f"locust-login-{uuid4().hex[:8]}"},
            name="/auth/login",
        )
        login_resp.raise_for_status()
        token = login_resp.json()["access_token"]
        self.headers = {"Authorization": f"Bearer {token}"}

        prod_resp = self.client.get(
            "/products",
            headers={**self.headers, "X-Correlation-ID": f"locust-init-{uuid4().hex[:8]}"},
            name="/products",
        )
        prod_resp.raise_for_status()
        self.product_ids = [item["id"] for item in prod_resp.json()]

    def _corr_headers(self) -> dict[str, str]:
        return {**self.headers, "X-Correlation-ID": f"locust-{uuid4().hex[:12]}"}

    @task(3)
    def get_health(self) -> None:
        self.client.get("/health", headers={"X-Correlation-ID": f"locust-{uuid4().hex[:12]}"}, name="/health")

    @task(2)
    def get_ready(self) -> None:
        self.client.get("/ready", headers={"X-Correlation-ID": f"locust-{uuid4().hex[:12]}"}, name="/ready")

    @task(4)
    def list_warehouses(self) -> None:
        self.client.get("/warehouses", headers=self._corr_headers(), name="/warehouses")

    @task(4)
    def list_products(self) -> None:
        self.client.get("/products", headers=self._corr_headers(), name="/products")

    @task(4)
    def list_orders(self) -> None:
        self.client.get("/orders", headers=self._corr_headers(), name="/orders")

    @task(3)
    def create_order(self) -> None:
        if not self.product_ids:
            return
        product_id = random.choice(self.product_ids)
        region = random.choice(REGIONS)
        headers = {
            **self._corr_headers(),
            "Idempotency-Key": f"locust-order-{uuid4().hex}",
        }
        self.client.post(
            "/orders",
            headers=headers,
            json={
                "delivery_region": region,
                "external_reference": f"LOCUST-{uuid4().hex[:8]}",
                "items": [{"product_id": product_id, "quantity": 1}],
            },
            name="/orders [POST]",
        )
