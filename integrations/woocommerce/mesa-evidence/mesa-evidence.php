<?php
/**
 * Plugin Name: MESA Evidence Bridge for WooCommerce
 * Description: Exposes read-only order evidence for MESA reconciliation. It does not create or modify orders.
 * Version: 0.1.0
 * Requires Plugins: woocommerce
 * Requires PHP: 8.0
 * License: GPL-2.0-or-later
 */

if (!defined('ABSPATH')) { exit; }

add_action('rest_api_init', function () {
    register_rest_route('mesa/v1', '/credential-scope', [
        'methods' => 'GET',
        'callback' => 'mesa_evidence_credential_scope',
        'permission_callback' => function () {
            return current_user_can('manage_woocommerce');
        },
    ]);
    register_rest_route('mesa/v1', '/orders/(?P<id>\\d+)', [
        'methods' => 'GET',
        'callback' => 'mesa_evidence_read_order',
        'permission_callback' => function () {
            return current_user_can('manage_woocommerce');
        },
        'args' => [
            'id' => ['required' => true, 'sanitize_callback' => 'absint'],
        ],
    ]);
});

function mesa_evidence_read_order(WP_REST_Request $request) {
    if (!function_exists('wc_get_order')) {
        return new WP_Error('woocommerce_unavailable', 'WooCommerce is not active.', ['status' => 503]);
    }
    $order = wc_get_order(absint($request['id']));
    if (!$order) {
        return new WP_Error('order_not_found', 'Order was not found.', ['status' => 404]);
    }
    return rest_ensure_response([
        'order_id' => (string) $order->get_id(),
        'status' => (string) $order->get_status(),
        'total' => (string) $order->get_total(),
        'currency' => (string) $order->get_currency(),
        'mesa_idempotency_key' => (string) $order->get_meta('_mesa_idempotency_key', true),
        'mesa_operation_id' => (string) $order->get_meta('_mesa_operation_id', true),
        'modified_gmt' => $order->get_date_modified() ? $order->get_date_modified()->date('c') : null,
        'epistemic_status' => 'OBSERVED',
        'source_reference' => 'woocommerce:read-only-rest-bridge',
    ]);
}


function mesa_evidence_credential_scope(WP_REST_Request $request) {
    global $wpdb;
    if (!function_exists('wc_api_hash') || !current_user_can('manage_woocommerce')) {
        return new WP_Error('credential_scope_unavailable', 'WooCommerce API key scope is unavailable.', ['status' => 403]);
    }
    $consumer_key = isset($_SERVER['PHP_AUTH_USER']) ? sanitize_text_field(wp_unslash($_SERVER['PHP_AUTH_USER'])) : '';
    if (!$consumer_key || strpos($consumer_key, 'ck_') !== 0) {
        return new WP_Error('consumer_key_missing', 'A WooCommerce REST consumer key is required.', ['status' => 401]);
    }
    $table = $wpdb->prefix . 'woocommerce_api_keys';
    $row = $wpdb->get_row($wpdb->prepare(
        "SELECT permissions FROM {$table} WHERE consumer_key = %s AND user_id = %d LIMIT 1",
        wc_api_hash($consumer_key),
        get_current_user_id()
    ), ARRAY_A);
    if (!$row || !isset($row['permissions'])) {
        return new WP_Error('consumer_key_not_found', 'The authenticated WooCommerce API key could not be read back.', ['status' => 403]);
    }
    $permissions = (string) $row['permissions'];
    $scopes = [];
    if ($permissions === 'read' || $permissions === 'read_write') { $scopes[] = 'read'; }
    if ($permissions === 'write' || $permissions === 'read_write') { $scopes[] = 'write'; }
    return rest_ensure_response([
        'effective_scopes' => $scopes,
        'credential_valid' => true,
        'permission_readback' => $permissions,
        'source_reference' => 'woocommerce:woocommerce_api_keys.permissions',
        'epistemic_status' => 'OBSERVED',
    ]);
}
