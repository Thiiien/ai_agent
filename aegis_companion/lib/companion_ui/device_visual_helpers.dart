import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:flutter/material.dart';

IconData deviceVisualIcon(ConnectedDevice device) {
  final String id = '${device.deviceId} ${device.externalId}'.toLowerCase();
  if (id.contains('lock.')) {
    return Icons.lock_outline_rounded;
  }
  if (id.contains('alarm_control_panel')) {
    return Icons.security_rounded;
  }
  if (id.contains('garage') || id.contains('gate')) {
    return Icons.garage_outlined;
  }
  if (id.contains('light.') || id.contains('lamp')) {
    return Icons.lightbulb_outline_rounded;
  }
  if (id.contains('climate.') ||
      id.contains('thermostat') ||
      id.contains('ac_')) {
    return Icons.thermostat_outlined;
  }
  if (id.contains('fan.')) {
    return Icons.wind_power_rounded;
  }
  if (id.contains('cover.') ||
      id.contains('curtain') ||
      id.contains('blind')) {
    return Icons.blinds_outlined;
  }
  if (device.controlType == 'sensor') {
    return Icons.sensors_rounded;
  }
  if (device.controlType == 'button') {
    return Icons.smart_button_rounded;
  }
  return Icons.power_settings_new_rounded;
}

String deviceFriendlyStateLabel(ConnectedDevice device) {
  if (device.controlType == 'toggle') {
    final String state = device.state.trim().toLowerCase();
    if (state == 'locked') {
      return 'Đã khóa';
    }
    if (state == 'unlocked') {
      return 'Đã mở khóa';
    }
    return device.isToggleOn ? 'Đang bật' : 'Đang tắt';
  }
  return device.displayValue;
}
