import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/approval_request_card.dart';
import 'package:flutter/material.dart';

class PersonalWorkspaceView extends StatefulWidget {
  const PersonalWorkspaceView({
    super.key,
    required this.controller,
  });

  final CompanionController controller;

  @override
  State<PersonalWorkspaceView> createState() => _PersonalWorkspaceViewState();
}

class _PersonalWorkspaceViewState extends State<PersonalWorkspaceView> {
  final TextEditingController _taskTitleController = TextEditingController();
  final TextEditingController _taskDueController = TextEditingController();

  @override
  void dispose() {
    _taskTitleController.dispose();
    _taskDueController.dispose();
    super.dispose();
  }

  void _submitNewTask() {
    final String title = _taskTitleController.text.trim();
    if (title.isEmpty) {
      return;
    }
    final String due = _taskDueController.text.trim();
    _taskTitleController.clear();
    _taskDueController.clear();
    unawaited(widget.controller.addTask(title: title, dueDate: due));
  }

  @override
  Widget build(BuildContext context) {
    final CompanionController controller = widget.controller;
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final List<ApprovalRequestInfo> pendingApprovals =
        controller.pendingApprovals;
    final List<TaskItem> tasks = controller.tasks;
    final List<SessionSummary> sessions = controller.sessions;

    return RefreshIndicator(
      onRefresh: () => controller.refreshWorkspace(),
      child: ListView(
        padding: const EdgeInsets.fromLTRB(
          AegisSpacing.lg,
          AegisSpacing.lg,
          AegisSpacing.lg,
          AegisSpacing.xxl,
        ),
        children: <Widget>[
          AegisResponsiveBody(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                if (pendingApprovals.isNotEmpty) ...<Widget>[
                  AegisSectionHeader(
                    title: 'Phê duyệt Bảo mật (Approval Request)',
                    icon: Icons.verified_user_outlined,
                    count: pendingApprovals.length,
                  ),
                  const SizedBox(height: AegisSpacing.md),
                  for (final ApprovalRequestInfo approval in pendingApprovals)
                    ApprovalRequestCard(
                      approval: approval,
                      controller: controller,
                    ),
                  const SizedBox(height: AegisSpacing.xl),
                ],
                AegisSectionHeader(
                  title: 'Công việc (Task)',
                  icon: Icons.task_alt_rounded,
                  count: tasks.length,
                ),
                const SizedBox(height: AegisSpacing.md),
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(AegisSpacing.lg),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: <Widget>[
                        TextField(
                          key: const Key('new_task_title_field'),
                          controller: _taskTitleController,
                          textInputAction: TextInputAction.next,
                          decoration: const InputDecoration(
                            labelText: 'Tiêu đề công việc mới',
                            prefixIcon: Icon(Icons.edit_note_rounded),
                          ),
                        ),
                        const SizedBox(height: AegisSpacing.md),
                        Row(
                          children: <Widget>[
                            Expanded(
                              child: TextField(
                                key: const Key('new_task_due_field'),
                                controller: _taskDueController,
                                textInputAction: TextInputAction.done,
                                onSubmitted: (_) => _submitNewTask(),
                                decoration: const InputDecoration(
                                  labelText: 'Hạn dự kiến (YYYY-MM-DD)',
                                  prefixIcon: Icon(
                                    Icons.calendar_today_outlined,
                                    size: 18,
                                  ),
                                ),
                              ),
                            ),
                            const SizedBox(width: AegisSpacing.sm),
                            FilledButton.icon(
                              key: const Key('add_task_button'),
                              onPressed: _submitNewTask,
                              icon: const Icon(Icons.add_rounded),
                              label: const Text('Thêm'),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(height: AegisSpacing.md),
                if (tasks.isEmpty)
                  const _WorkspaceEmptyCard(
                    icon: Icons.check_circle_outline_rounded,
                    message: 'Hiện chưa có Task nào.',
                  )
                else
                  for (final TaskItem task in tasks)
                    Padding(
                      padding: const EdgeInsets.only(bottom: AegisSpacing.sm),
                      child: Card(
                        child: ListTile(
                          contentPadding: const EdgeInsets.symmetric(
                            horizontal: AegisSpacing.sm,
                            vertical: AegisSpacing.xs,
                          ),
                          leading: IconButton(
                            key: Key('task_toggle_${task.id}'),
                            tooltip: task.isCompleted
                                ? 'Đánh dấu chưa xong'
                                : 'Đánh dấu hoàn thành',
                            icon: Icon(
                              task.isCompleted
                                  ? Icons.check_circle_rounded
                                  : Icons.radio_button_unchecked_rounded,
                              color: task.isCompleted
                                  ? semantic.success
                                  : semantic.mutedText,
                            ),
                            onPressed: () => controller.toggleTaskStatus(task),
                          ),
                          title: Text(
                            task.title,
                            style: Theme.of(context).textTheme.bodyMedium
                                ?.copyWith(
                                  fontWeight: FontWeight.w500,
                                  color: task.isCompleted
                                      ? semantic.mutedText
                                      : scheme.onSurface,
                                  decoration: task.isCompleted
                                      ? TextDecoration.lineThrough
                                      : null,
                                ),
                          ),
                          subtitle: task.dueDate.isNotEmpty
                              ? Padding(
                                  padding: const EdgeInsets.only(
                                    top: AegisSpacing.xs,
                                  ),
                                  child: Text(
                                    'Hạn: ${task.dueDate}',
                                    style: Theme.of(
                                      context,
                                    ).textTheme.labelSmall,
                                  ),
                                )
                              : null,
                          trailing: IconButton(
                            key: Key('task_delete_${task.id}'),
                            tooltip: 'Xóa công việc',
                            icon: Icon(
                              Icons.delete_outline_rounded,
                              color: semantic.mutedText,
                            ),
                            onPressed: () => controller.deleteTask(task.id),
                          ),
                        ),
                      ),
                    ),
                const SizedBox(height: AegisSpacing.xl),
                AegisSectionHeader(
                  title: 'Phiên hội thoại (Session)',
                  icon: Icons.forum_outlined,
                  count: sessions.length,
                ),
                const SizedBox(height: AegisSpacing.md),
                if (sessions.isEmpty)
                  const _WorkspaceEmptyCard(
                    icon: Icons.chat_bubble_outline_rounded,
                    message: 'Chưa có phiên hội thoại nào được lưu.',
                  )
                else
                  for (final SessionSummary session in sessions)
                    Padding(
                      padding: const EdgeInsets.only(bottom: AegisSpacing.sm),
                      child: Card(
                        child: ListTile(
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(AegisRadius.md),
                          ),
                          onTap: () => controller.openSession(
                            session.sessionId,
                          ),
                          leading: Container(
                            width: 40,
                            height: 40,
                            decoration: BoxDecoration(
                              color: scheme.surfaceContainerLow,
                              borderRadius: BorderRadius.circular(
                                AegisRadius.sm,
                              ),
                            ),
                            child: Icon(
                              Icons.forum_outlined,
                              size: 20,
                              color: scheme.primary,
                            ),
                          ),
                          title: Text(
                            session.title.isEmpty
                                ? session.sessionId
                                : session.title,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: Theme.of(context).textTheme.titleSmall,
                          ),
                          subtitle: Text(
                            '${session.turnCount} lượt trao đổi',
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                          trailing: IconButton(
                            key: Key('session_delete_${session.sessionId}'),
                            tooltip: 'Xóa phiên hội thoại',
                            icon: Icon(
                              Icons.delete_outline_rounded,
                              color: semantic.mutedText,
                            ),
                            onPressed: () =>
                                controller.deleteSession(session.sessionId),
                          ),
                        ),
                      ),
                    ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _WorkspaceEmptyCard extends StatelessWidget {
  const _WorkspaceEmptyCard({
    required this.icon,
    required this.message,
  });

  final IconData icon;
  final String message;

  @override
  Widget build(BuildContext context) {
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    return Card(
      child: Padding(
        padding: const EdgeInsets.symmetric(
          horizontal: AegisSpacing.lg,
          vertical: AegisSpacing.xl,
        ),
        child: Column(
          children: <Widget>[
            Icon(icon, size: 28, color: semantic.mutedText),
            const SizedBox(height: AegisSpacing.sm),
            Text(
              message,
              textAlign: TextAlign.center,
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                color: semantic.mutedText,
              ),
            ),
          ],
        ),
      ),
    );
  }
}
