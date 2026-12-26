<?php
// Run inside the WordPress container after MariaDB and Apache are ready.
define('WP_INSTALLING', true);
require '/var/www/html/wp-load.php';
require ABSPATH . 'wp-admin/includes/upgrade.php';

if (!is_blog_installed()) {
    wp_install('OTUS', 'reviewer', 'reviewer@example.invalid', false, '',
        getenv('PORTAL_ADMIN_PASSWORD'), 'ru_RU');
}
$theme = WP_CONTENT_DIR . '/themes/otus-portal';
if (!is_dir($theme) && !mkdir($theme, 0755, true)) {
    throw new RuntimeException('Cannot create theme directory');
}
foreach (['index.php', 'style.css'] as $asset) {
    if (!copy('/opt/portal/' . $asset, "$theme/$asset")) {
        throw new RuntimeException('Cannot install theme');
    }
}
switch_theme('otus-portal');
update_option('permalink_structure', '/articles/%postname%/');
update_option('blog_public', 0);
flush_rewrite_rules();

$wxr = simplexml_load_file('/opt/portal/materials.xml', 'SimpleXMLElement', LIBXML_NONET);
if ($wxr === false || count($wxr->channel->item) !== 11) {
    throw new RuntimeException('Expected eleven training materials');
}
foreach ($wxr->channel->item as $item) {
    $data = $item->children('http://wordpress.org/export/1.2/');
    $slug = (string) $data->post_name;
    if (get_page_by_path($slug, OBJECT, 'post')) {
        continue;
    }
    $lesson = '';
    foreach ($data->postmeta as $meta) {
        if ((string) $meta->meta_key === 'otus_lesson') {
            $lesson = (string) $meta->meta_value;
        }
    }
    $id = wp_insert_post(wp_slash([
        'post_name' => $slug,
        'post_title' => (string) $item->title,
        'post_excerpt' => (string) $item->children('http://wordpress.org/export/1.2/excerpt/')->encoded,
        'post_content' => (string) $item->children('http://purl.org/rss/1.0/modules/content/')->encoded,
        'post_status' => 'publish',
        'post_type' => 'post',
    ]), true);
    if (is_wp_error($id) || !$id || !add_post_meta($id, 'otus_lesson', $lesson, true)) {
        throw new RuntimeException('Training material import failed');
    }
}
