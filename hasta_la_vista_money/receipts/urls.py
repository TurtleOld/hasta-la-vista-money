from django.urls import path
from django.views.generic import RedirectView

from hasta_la_vista_money.receipts.apis import (
    DataUrlAPIView,
    ProductAutocompleteAPIView,
    ReceiptCreateAPIView,
    ReceiptDeleteAPIView,
    ReceiptListAPIView,
    ReceiptsByGroupAPIView,
    ScanQRAPIView,
    SellerAutocompleteAPIView,
    SellerCreateAPIView,
    SellerDetailAPIView,
)
from hasta_la_vista_money.receipts.views import (
    CategoryMergeProposalKeepView,
    CategoryMergeProposalMergeView,
    CategoryMergeProposalView,
    ReceiptAnalyticsCategoryDrilldownView,
    ReceiptAnalyticsProductDrilldownView,
    ReceiptAnalyticsView,
    ReceiptCreateView,
    ReceiptDeleteView,
    ReceiptDetailView,
    ReceiptProcessingLogDeleteView,
    ReceiptProcessingLogRetryView,
    ReceiptProcessingNotificationView,
    ReceiptUpdateView,
    ReceiptView,
    SellerCreateView,
    SellerUpdateView,
    UploadImageView,
)

app_name = 'receipts'

_PRODUCTS_REDIRECT = RedirectView.as_view(
    pattern_name='receipts:analytics',
    permanent=True,
)

urlpatterns = [
    path('', ReceiptView.as_view(), name='list'),
    path('analytics/', ReceiptAnalyticsView.as_view(), name='analytics'),
    path(
        'analytics/category/',
        ReceiptAnalyticsCategoryDrilldownView.as_view(),
        name='analytics_category',
    ),
    path(
        'analytics/product/',
        ReceiptAnalyticsProductDrilldownView.as_view(),
        name='analytics_product',
    ),
    path('create/', ReceiptCreateView.as_view(), name='create'),
    path(
        'create_seller/',
        SellerCreateView.as_view(),
        name='create_seller',
    ),
    path(
        'seller/<int:pk>/update/',
        SellerUpdateView.as_view(),
        name='update_seller',
    ),
    path('update/<int:pk>/', ReceiptUpdateView.as_view(), name='update'),
    path('view/<int:pk>/', ReceiptDetailView.as_view(), name='view'),
    path('<int:pk>/', ReceiptDeleteView.as_view(), name='delete'),
    path(
        'delete/<int:pk>/',
        ReceiptDeleteAPIView.as_view(),
        name='delete_api',
    ),
    path(
        'list/',
        ReceiptListAPIView.as_view(),
        name='api_list',
    ),
    path(
        'create-receipt/',
        ReceiptCreateAPIView.as_view(),
        name='receipt_api_create',
    ),
    path(
        'image/',
        DataUrlAPIView.as_view(),
        name='receipt_image',
    ),
    path(
        'seller/create/',
        SellerCreateAPIView.as_view(),
        name='seller_create_api',
    ),
    path(
        'seller/<int:id>/',
        SellerDetailAPIView.as_view(),
        name='seller',
    ),
    path('products', _PRODUCTS_REDIRECT, name='products'),
    path('products/', _PRODUCTS_REDIRECT),
    path(
        'upload/',
        UploadImageView.as_view(),
        name='upload',
    ),
    path(
        'scan-qr/',
        ScanQRAPIView.as_view(),
        name='scan_qr_api',
    ),
    path(
        'processing/<int:pk>/retry/',
        ReceiptProcessingLogRetryView.as_view(),
        name='processing_retry',
    ),
    path(
        'processing/<int:pk>/delete/',
        ReceiptProcessingLogDeleteView.as_view(),
        name='processing_delete',
    ),
    path(
        'processing/notifications/',
        ReceiptProcessingNotificationView.as_view(),
        name='processing_notifications',
    ),
    path(
        'seller-autocomplete/',
        SellerAutocompleteAPIView.as_view(),
        name='seller_autocomplete_api',
    ),
    path(
        'product-autocomplete/',
        ProductAutocompleteAPIView.as_view(),
        name='product_autocomplete_api',
    ),
    path(
        'by-group/',
        ReceiptsByGroupAPIView.as_view(),
        name='by_group',
    ),
    path(
        'category-twins/',
        CategoryMergeProposalView.as_view(),
        name='category_twins',
    ),
    path(
        'category-twins/<int:pk>/merge/',
        CategoryMergeProposalMergeView.as_view(),
        name='category_twins_merge',
    ),
    path(
        'category-twins/<int:pk>/keep/',
        CategoryMergeProposalKeepView.as_view(),
        name='category_twins_keep',
    ),
]
