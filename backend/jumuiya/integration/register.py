# backend/jumuiya/integration/register.py

from __future__ import annotations

from backend.jumuiya.core.database import ensure_indexes
from backend.jumuiya.core.errors import register_error_handlers
from backend.jumuiya.calendar.routes import calendar_bp

from backend.jumuiya.integration.auth_bridge import (
    install_auth_bridge,
)

from backend.jumuiya.notifications.routes import (
    notifications_bp,
)

from backend.jumuiya.identity.routes import identity_bp
from backend.jumuiya.wallet.routes import wallet_bp
from backend.jumuiya.marketplace.routes import marketplace_bp

from backend.jumuiya.biashara.routes import biashara_bp
from backend.jumuiya.biashara.contracts import contracts_bp
from backend.jumuiya.biashara.factory import factory_bp
from backend.jumuiya.biashara.hr import hr_bp
from backend.jumuiya.biashara.payments import payments_bp
from backend.jumuiya.biashara.integrations import integrations_bp
from backend.jumuiya.biashara.whatsapp import whatsapp_bp
from backend.jumuiya.biashara.analytics.routes import (
    analytics_bp,
)

from backend.jumuiya.shamba.routes import shamba_bp

from backend.jumuiya.biashara.intelligence.routes.intelligence import (
    intelligence_bp,
)

from backend.jumuiya.biashara.intelligence.routes.economic import (
    economic_bp,
)

from backend.jumuiya.elimu.routes import elimu_bp
from backend.jumuiya.community.routes import community_bp
from backend.jumuiya.community.world_events_routes import world_events_bp
from backend.jumuiya.platform_admin_routes import platform_admin_bp
from backend.jumuiya.faith.missionpulse.routes import missionpulse_bp
from backend.jumuiya.core.database import collection

from backend.jumuiya.core.offline_sync_routes import offline_sync_bp
from backend.jumuiya.revelaai.routes import revelaai_bp

# =========================================================
# JUMUIYA REGISTRATION
# =========================================================

def register_jumuiya(app):
    """
    Register the complete Jumuiya ecosystem inside
    the existing RevelaCode Flask application.

    Architecture:

        RevelaCode Authentication
                │
                ▼
        Jumuiya Authentication Bridge
                │
                ├── Identity
                ├── Wallet
                ├── Marketplace
                ├── Biashara
                │     ├── Operations
                │     ├── Analytics
                │     ├── Market Intelligence
                │     └── Economic Data
                ├── Shamba
                ├── Elimu
                └── Community
    """

    logger = app.logger

    logger.info(
        "=================================================="
    )
    logger.info(
        "Starting Jumuiya platform registration..."
    )

    # =====================================================
    # DATABASE / INDEXES
    # =====================================================

    try:

        ensure_indexes()

        logger.info(
            "✅ Jumuiya database indexes ready."
        )

        # Remove temporary prototype persistence from the first World Events
        # draft. News, source health, preferences and interactions now live
        # only in the backend's short-lived memory cache / the user's device.
        for legacy_world_events_collection in (
            "jumuiya_world_events",
            "jumuiya_world_event_sources",
            "jumuiya_world_event_preferences",
            "jumuiya_world_event_activity",
        ):
            collection(legacy_world_events_collection).drop()

        logger.info(
            "World Events legacy MongoDB collections cleared; no replacement collections are created."
        )

        # Sample fixtures are seeded only by an authenticated platform-admin
        # request. Application startup has no user identity to scope visibility to.
        logger.info(
            "Jumuiya admin sample data will be seeded when an authorized admin opens the sample-data workspace."
        )

    except Exception:

        logger.exception(
            "❌ Jumuiya database/index initialization failed."
        )

        raise

    # =====================================================
    # ERROR HANDLERS
    # =====================================================

    register_error_handlers(app)

    logger.info(
        "✅ Jumuiya error handlers registered."
    )

    # =====================================================
    # AUTHENTICATION BRIDGE
    # =====================================================

    install_auth_bridge(app)

    logger.info(
        "✅ Jumuiya authentication bridge installed."
    )

    # =====================================================
    # FAITH HUB — MISSIONPULSE
    # =====================================================

    collection("jumuiya_missionpulse_organizations").create_index(
        [("type", 1), ("status", 1), ("name", 1)],
        name="ix_missionpulse_org_type_status_name",
    )
    collection("jumuiya_missionpulse_memberships").create_index(
        [("user_id", 1), ("org_id", 1)],
        unique=True,
        name="uq_missionpulse_membership_user_org",
    )
    collection("jumuiya_missionpulse_cases").create_index(
        [("church_id", 1), ("updated_at", -1)],
        name="ix_missionpulse_cases_church_updated",
    )
    collection("jumuiya_missionpulse_outreach").create_index(
        [("church_id", 1), ("starts_at", -1)],
        name="ix_missionpulse_outreach_church_start",
    )
    collection("jumuiya_missionpulse_sync_receipts").create_index(
        [("user_id", 1), ("client_id", 1)],
        unique=True,
        name="uq_missionpulse_sync_user_client",
    )
    collection("jumuiya_missionpulse_audit").create_index(
        [("org_id", 1), ("created_at", -1)],
        name="ix_missionpulse_audit_org_created",
    )
    app.register_blueprint(
        missionpulse_bp,
        url_prefix="/api/jumuiya/faith/missionpulse",
    )
    logger.info("MissionPulse API registered at /api/jumuiya/faith/missionpulse")

    # =====================================================
    # IDENTITY
    # =====================================================

    app.register_blueprint(
        identity_bp,
        url_prefix="/api/jumuiya/identity",
    )

    logger.info(
        "✅ Jumuiya Identity registered."
    )

    app.register_blueprint(
        notifications_bp,
        url_prefix="/api/jumuiya/notifications",
    )

    app.register_blueprint(
        calendar_bp,
        url_prefix="/api/jumuiya/calendar",
    )
    logger.info("RevelaCode Calendar registered at /api/jumuiya/calendar")

    app.register_blueprint(
        offline_sync_bp,
        url_prefix="/api/jumuiya/sync",
    )
    app.register_blueprint(
        revelaai_bp,
        url_prefix="/api/jumuiya/revelaai",
    )

    # Idempotency and queue indexes are required before native clients can sync.
    collection("jumuiya_offline_sync_receipts").create_index(
        [("user_id", 1), ("event_id", 1)],
        unique=True,
        name="uq_offline_sync_user_event",
    )
    collection("jumuiya_offline_sync_receipts").create_index(
        [("user_id", 1), ("status", 1), ("updated_at", 1)],
        name="ix_offline_sync_user_status_updated",
    )
    collection("jumuiya_revelaai_automation_preferences").create_index(
        [("user_id", 1), ("module", 1)],
        unique=True,
        name="uq_revelaai_preferences_user_module",
    )
    collection("jumuiya_revelaai_message_outbox").create_index(
        [("user_id", 1), ("status", 1), ("created_at", -1)],
        name="ix_revelaai_outbox_user_status_created",
    )

    # =====================================================
    # WALLET
    # =====================================================

    app.register_blueprint(
        wallet_bp,
        url_prefix="/api/jumuiya/wallet",
    )

    logger.info(
        "✅ Jumuiya Wallet registered."
    )

    # =====================================================
    # MARKETPLACE
    # =====================================================

    app.register_blueprint(
        marketplace_bp,
        url_prefix="/api/jumuiya/marketplace",
    )

    logger.info(
        "✅ Jumuiya Marketplace registered."
    )

    # =====================================================
    # BIASHARA
    # =====================================================

    app.register_blueprint(
        biashara_bp,
        url_prefix="/api/jumuiya/biashara",
    )

    app.register_blueprint(
        contracts_bp,
        url_prefix="/api/jumuiya/biashara",
    )

    app.register_blueprint(
        factory_bp,
        url_prefix="/api/jumuiya/biashara",
    )

    app.register_blueprint(
        hr_bp,
        url_prefix="/api/jumuiya/biashara",
    )

    app.register_blueprint(
        payments_bp,
        url_prefix="/api/jumuiya/biashara",
    )

    app.register_blueprint(
        integrations_bp,
        url_prefix="/api/jumuiya/biashara",
    )

    app.register_blueprint(
        whatsapp_bp,
        url_prefix="/api/jumuiya/biashara",
    )

    logger.info(
        "✅ Jumuiya Biashara contracts registered."
    )

    # =====================================================
    # BIASHARA ANALYTICS
    # =====================================================

    app.register_blueprint(
        analytics_bp,
        url_prefix="/api/jumuiya/biashara/analytics",
    )

    logger.info(
        "✅ Biashara Analytics registered."
    )

    # =====================================================
    # BIASHARA MARKET INTELLIGENCE
    # =====================================================

    app.register_blueprint(
        intelligence_bp,
        url_prefix="/api/jumuiya/biashara/intelligence",
    )

    logger.info(
        "✅ Biashara Market Intelligence registered."
    )

    # =====================================================
    # BIASHARA LIVE ECONOMIC DATA
    # =====================================================

    app.register_blueprint(
        economic_bp,
        url_prefix="/api/jumuiya/biashara/economic",
    )

    logger.info(
        "✅ Biashara Live Economic Intelligence registered."
    )

    # =====================================================
    # SHAMBA
    # =====================================================

    collection("jumuiya_shamba_crop_journey").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("crop_id", 1), ("recorded_at", -1)],
        name="ix_shamba_crop_journey_owner_farm_crop_date",
    )
    collection("jumuiya_shamba_crop_tasks").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("crop_id", 1), ("created_at", -1)],
        name="ix_shamba_crop_tasks_owner_farm_crop_created",
    )

    # Farmer OS operational record indexes.
    collection("jumuiya_shamba_plots").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("status", 1)],
        name="ix_shamba_plots_owner_farm_status",
    )
    collection("jumuiya_shamba_livestock").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("status", 1)],
        name="ix_shamba_livestock_owner_farm_status",
    )
    collection("jumuiya_shamba_livestock_production").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("group_id", 1), ("recorded_at", -1)],
        name="ix_shamba_livestock_production_owner_farm_group_date",
    )
    collection("jumuiya_shamba_veterinary_records").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("group_id", 1), ("occurred_at", -1)],
        name="ix_shamba_veterinary_owner_farm_group_date",
    )
    collection("jumuiya_shamba_crops").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("plot_id", 1), ("created_at", -1)],
        name="ix_shamba_crops_owner_farm_plot_created",
    )
    collection("jumuiya_shamba_operations_tasks").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("status", 1), ("due_date", 1)],
        name="ix_shamba_operations_tasks_owner_farm_due",
    )
    collection("jumuiya_shamba_ledger").create_index(
        [("owner_user_id", 1), ("farm_id", 1), ("occurred_at", -1)],
        name="ix_shamba_ledger_owner_farm_date",
    )

    app.register_blueprint(
        shamba_bp,
        url_prefix="/api/jumuiya/shamba",
    )

    logger.info(
        "✅ Jumuiya Shamba registered."
    )

    # =====================================================
    # ELIMU
    # =====================================================

    app.register_blueprint(
        elimu_bp,
        url_prefix="/api/jumuiya/elimu",
    )

    logger.info(
        "✅ Jumuiya Elimu registered."
    )

    # =====================================================
    # COMMUNITY
    # =====================================================

    app.register_blueprint(
        community_bp,
        url_prefix="/api/jumuiya/community",
    )

    logger.info(
        "✅ Jumuiya Community registered."
    )

    # World Events uses public feeds and a bounded in-process cache only.
    # News articles, source-health snapshots, interests and interactions are
    # never written to MongoDB.
    app.register_blueprint(
        world_events_bp,
        url_prefix="/api/jumuiya/community/world-events",
    )

    logger.info(
        "✅ RevelaCode World Events registered at /api/jumuiya/community/world-events."
    )

    # =====================================================
    # PLATFORM ADMIN — CROSS-HUB PROFILE DIRECTORY
    # =====================================================

    app.register_blueprint(
        platform_admin_bp,
        url_prefix="/api/jumuiya/admin",
    )

    logger.info(
        "Jumuiya Platform Admin routes registered."
    )

    # =====================================================
    # COMPLETE
    # =====================================================

    logger.info(
        "✅ Jumuiya platform registered successfully."
    )

    logger.info(
        "Hubs: Biashara | Shamba | Elimu | Community"
    )

    logger.info(
        "Biashara: Operations | Analytics | Intelligence | Economic Data"
    )

    logger.info(
        "Shared: Identity | Wallet | Marketplace"
    )

    logger.info(
        "=================================================="
    )

    return True
