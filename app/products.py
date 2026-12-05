from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.dependencies import Principal, get_current_principal, require_organization_id, require_roles
from app.models import Product, UserRole
from app.schemas import ProductCreate, ProductResponse, ProductUpdate

router = APIRouter(prefix="/products", tags=["products"])

MANAGER_ROLES = (
    UserRole.SUPER_ADMIN.value,
    UserRole.ORGANIZATION_ADMIN.value,
    UserRole.WAREHOUSE_MANAGER.value,
)


async def _get_product(db: AsyncSession, organization_id: int, product_id: int) -> Product:
    product = await db.scalar(
        select(Product).where(Product.id == product_id, Product.organization_id == organization_id)
    )
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return product


@router.post("", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
async def create_product(
    request: ProductCreate,
    principal: Principal = Depends(require_roles(*MANAGER_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    organization_id = require_organization_id(principal)
    product = Product(
        organization_id=organization_id,
        sku=request.sku.strip().upper(),
        name=request.name.strip(),
        description=request.description,
        is_active=request.is_active,
    )
    db.add(product)
    try:
        await db.commit()
        await db.refresh(product)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="SKU already exists") from exc
    return ProductResponse.model_validate(product)


@router.get("", response_model=list[ProductResponse])
async def list_products(
    is_active: bool | None = Query(default=None),
    sku: str | None = Query(default=None),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[ProductResponse]:
    organization_id = require_organization_id(principal)
    stmt = select(Product).where(Product.organization_id == organization_id).order_by(Product.id)
    if is_active is not None:
        stmt = stmt.where(Product.is_active.is_(is_active))
    if sku is not None:
        stmt = stmt.where(Product.sku == sku.strip().upper())
    products = (await db.scalars(stmt)).all()
    return [ProductResponse.model_validate(product) for product in products]


@router.get("/{product_id}", response_model=ProductResponse)
async def get_product(
    product_id: int,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    organization_id = require_organization_id(principal)
    product = await _get_product(db, organization_id, product_id)
    return ProductResponse.model_validate(product)


@router.patch("/{product_id}", response_model=ProductResponse)
async def update_product(
    product_id: int,
    request: ProductUpdate,
    principal: Principal = Depends(require_roles(*MANAGER_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    organization_id = require_organization_id(principal)
    product = await _get_product(db, organization_id, product_id)

    if request.name is not None:
        product.name = request.name.strip()
    if "description" in request.model_fields_set:
        product.description = request.description
    if request.is_active is not None:
        product.is_active = request.is_active

    await db.commit()
    await db.refresh(product)
    return ProductResponse.model_validate(product)


@router.delete("/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(
    product_id: int,
    principal: Principal = Depends(require_roles(*MANAGER_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    organization_id = require_organization_id(principal)
    product = await _get_product(db, organization_id, product_id)
    await db.delete(product)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
