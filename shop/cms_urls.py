from django.urls import path

from shop import cms_views as v

urlpatterns = [
    path("cms/blocks/", v.CmsBlockListView.as_view(), name="cms-blocks"),
    path("cms/blocks/<int:id>/", v.CmsBlockDetailView.as_view(), name="cms-block"),
    path("cms/blocks/<int:id>/publish/", v.CmsBlockPublishView.as_view(), name="cms-block-publish"),
    path("cms/blocks/<int:id>/unpublish/", v.CmsBlockUnpublishView.as_view(), name="cms-block-unpublish"),
    path("cms/blocks/<int:id>/image/", v.CmsBlockImageView.as_view(), name="cms-block-image"),
    path("cms/blocks/<int:id>/rollback/", v.CmsBlockRollbackView.as_view(), name="cms-block-rollback"),
    path("cms/blocks/<int:id>/preview-link/", v.CmsBlockPreviewLinkView.as_view(), name="cms-block-preview"),
    path("cms/blocks/<int:id>/revisions/", v.CmsBlockRevisionsView.as_view(), name="cms-block-revisions"),
    path("public/content/", v.PublicContentView.as_view(), name="public-content"),
    path("public/pages/<slug:slug>/", v.PublicPageView.as_view(), name="public-page"),
    path("public/preview/<str:token>/", v.PublicPreviewView.as_view(), name="public-preview"),
]
