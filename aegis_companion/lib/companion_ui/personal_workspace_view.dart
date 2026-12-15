import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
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
    final List<ApprovalRequestInfo> pendingApprovals =
        controller.pendingApprovals;
    final List<TaskItem> tasks = controller.tasks;
    final List<SessionSummary> sessions = controller.sessions;

    return ListView(
      padding: const EdgeInsets.all(16),
      children: <Widget>[
        if (pendingApprovals.isNotEmpty) ...<Widget>[
          Text(
            'Phê duyệt Bảo mật (Approval Request)',
            style: Theme.of(context).textTheme.titleMedium,
          ),
          const SizedBox(height: 8),
          for (final ApprovalRequestInfo approval in pendingApprovals)
            ApprovalRequestCard(
              approval: approval,
              controller: controller,
            ),
          const SizedBox(height: 16),
        ],
        Text(
          'Công việc (Task)',
          style: Theme.of(context).textTheme.titleMedium,
        ),
        const SizedBox(height: 8),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                TextField(
                  key: const Key('new_task_title_field'),
                  controller: _taskTitleController,
                  decoration: const InputDecoration(
                    labelText: 'Tiêu đề công việc mới',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 8),
                Row(
                  children: <Widget>[
                    Expanded(
                      child: TextField(
                        key: const Key('new_task_due_field'),
                        controller: _taskDueController,
                        decoration: const InputDecoration(
                          labelText: 'Hạn dự kiến (YYYY-MM-DD)',
                          border: OutlineInputBorder(),
                          isDense: true,
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    FilledButton.icon(
                      key: const Key('add_task_button'),
                      onPressed: _submitNewTask,
                      icon: const Icon(Icons.add),
                      label: const Text('Thêm'),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 8),
        if (tasks.isEmpty)
          const Padding(
            padding: EdgeInsets.symmetric(vertical: 8),
            child: Text('Hiện chưa có Task nào.'),
          )
        else
          for (final TaskItem task in tasks)
            Card(
              child: ListTile(
                leading: IconButton(
                  key: Key('task_toggle_${task.id}'),
                  icon: Icon(
                    task.isCompleted
                        ? Icons.check_box
                        : Icons.check_box_outline_blank,
                  ),
                  onPressed: () => controller.toggleTaskStatus(task),
                ),
                title: Text(
                  task.title,
                  style: TextStyle(
                    decoration: task.isCompleted
                        ? TextDecoration.lineThrough
                        : null,
                  ),
                ),
                subtitle: task.dueDate.isNotEmpty
                    ? Text('Hạn: ${task.dueDate}')
                    : null,
                trailing: IconButton(
                  key: Key('task_delete_${task.id}'),
                  icon: const Icon(Icons.delete_outline),
                  onPressed: () => controller.deleteTask(task.id),
                ),
              ),
            ),
        const SizedBox(height: 24),
        Text(
          'Phiên hội thoại (Session)',
          style: Theme.of(context).textTheme.titleMedium,
        ),
        const SizedBox(height: 8),
        if (sessions.isEmpty)
          const Padding(
            padding: EdgeInsets.symmetric(vertical: 8),
            child: Text('Chưa có phiên hội thoại nào được lưu.'),
          )
        else
          for (final SessionSummary session in sessions)
            Card(
              child: ListTile(
                onTap: () => controller.openSession(session.sessionId),
                leading: const Icon(Icons.forum_outlined),
                title: Text(
                  session.title.isEmpty ? session.sessionId : session.title,
                ),
                subtitle: Text('${session.turnCount} lượt trao đổi'),
                trailing: IconButton(
                  key: Key('session_delete_${session.sessionId}'),
                  icon: const Icon(Icons.delete_outline),
                  onPressed: () => controller.deleteSession(session.sessionId),
                ),
              ),
            ),
      ],
    );
  }
}
