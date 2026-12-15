"""Shared dispatch for instance-targets, deploy-issues, image-deploy and workorder-deploy."""
from . import image_deploy, targets, workorder_deploy

COMMANDS = frozenset(("instance-targets", "deploy-issues", "image-deploy", "workorder-deploy"))


def register(subparsers):
    targets.register(subparsers)
    image_deploy.register(subparsers)
    workorder_deploy.register(subparsers)


def run(api, args):
    if args.command in ("instance-targets", "deploy-issues"):
        return targets.run(api, args)
    if args.command == "image-deploy":
        return image_deploy.image_deploy(api, args)
    return workorder_deploy.workorder_deploy(api, args)
